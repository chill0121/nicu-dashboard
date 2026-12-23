"""Deterministic synthetic NICU stay: FHIR-shaped resources plus ground-truth note facts.

Everything here is invented. Names are "Twin A" / "Twin B"; the birth date is computed
from a fixed fake end date (never a real date). Notes are built sentence by sentence, and
every fact quote is a verbatim slice of its own sentence, so the real quote guard keeps
all of it (a test asserts zero drops).

Calendar shape per patient (days are local days in America/Los_Angeles, day 0 = birth):
- an API weight daily (the first patient's last three days fall, for the follow-up rule),
  vitals twice a day, head and length weekly, labs with one flagged high and one low;
- an MD progress note and two nursing notes a day, plus a rotating specialist note;
- bradycardia pattern per day: timed clock events (e.g. 02:15), untimed counts, or none;
- day 8 has only a physical-therapy note (brady "not stated"), day 10 only no-event
  statements, day 5 has a note weight that conflicts with the API weight.

facts-v2 coverage (every field, all guard-clean): MD notes carry a "Current Diet:" order
line (per-feed volume before "Infuse Over (min)"), an intake table with a "24 Hour Total"
row,
a weight in g or in kg with lb/oz, a "Weight change:" line (never a weight), on days
with events "occasional events" (count not stated), and from the first event day on a
dated B/D row naming the latest event day so far, copied forward into later MD notes
(also on no-event days) as real notes do; the tracker attributes it to that date. Nursing notes
carry IDFS scores on their own lines, "Pump feeding" (route not stated) and an explicit
no-event statement (brady_status none_reported). Dietitian notes carry a plan order
(cal, HMF, mL/kg/day, Q3 hr). Specialist notes are brady_status not_mentioned.
"""

import base64
import hashlib
import random
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from nicu.ai.text import html_to_text
from nicu.config import PatientConfig
from nicu.extract.schema import (
    BradyEvent,
    Caffeine,
    Crib,
    Feed,
    FeedingOrder,
    IdfsScore,
    Intake,
    NoteEvent,
    NoteFacts,
    NoteMeasurement,
    OralTotal,
    RespSupport,
)

__all__ = ["FAKE_END_DATE", "TIMEZONE", "SyntheticStay", "generate_stay"]

FAKE_END_DATE = date(2031, 3, 31)  # fixed fake reference: the last day of the stay
TIMEZONE = "America/Los_Angeles"
_ZONE = ZoneInfo(TIMEZONE)
_NUCC = "urn:oid:2.16.840.1.113883.6.101"
_LOINC = "http://loinc.org"
_UCUM = "http://unitsofmeasure.org"

CONFLICT_DAY = 5
ONLY_THERAPY_DAY = 8
CAFFEINE_STOP_DAY = 10
NO_EVENTS_DAY = 10
FIRST_TIMED_DAY = 2
UNTIMED_DAY = 4

# (NUCC code, display, note type label, author_role)
_ROLES = {
    "md": ("2080N0001X", "Neonatal-Perinatal Medicine", "Progress Notes", "physician_neonatology"),
    "nurse": ("163W00000X", "Registered Nurse", "Nursing Note", "nurse"),
    "pt": ("225100000X", "Physical Therapist", "Therapy Note", "physical_therapy"),
    "ot": ("225X00000X", "Occupational Therapist", "Therapy Note", "occupational_therapy"),
    "slp": ("235Z00000X", "Speech-Language Pathologist", "Therapy Note", "speech_therapy"),
    "music": ("225A00000X", "Music Therapist", "Therapy Note", "music_therapy"),
    "lactation": ("175L00000X", "Lactation Consultant", "Lactation Note", "lactation"),
    "dietitian": ("133V00000X", "Dietitian, Registered", "Nutrition Note", "dietitian"),
}
_ROTATION = ("dietitian", "pt", "ot", "slp", "music", "lactation")  # by day % 6

_MILKS = (
    ("fortified maternal milk", "fortified"),
    ("maternal milk", "mother"),
    ("donor milk", "donor"),
    ("formula", "formula"),
)


@dataclass(frozen=True)
class SyntheticStay:
    resources: dict[str, list[dict]]  # patient key -> FHIR resources
    facts: dict[str, NoteFacts]  # text_hash -> ground-truth facts
    patients: tuple[PatientConfig, ...]


def _utc(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=_ZONE).astimezone(UTC)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


class _Note:
    """Sentences plus the facts their quotes support."""

    def __init__(self, role: str, label: str, dol: int):
        self.role = role
        self.sentences = [f"{label} {_ROLES[role][2].lower()}, day of life {dol}."]
        self.blocks: dict[int, str] = {}  # extra HTML (tables) before sentence index
        self.feeds: list[Feed] = []
        self.idfs: list[IdfsScore] = []
        self.order: FeedingOrder | None = None
        self.intakes: list[Intake] = []
        self.brady_status = "not_mentioned"
        self.none_quote: str | None = None
        self.brady: list[BradyEvent] = []
        self.meas: list[NoteMeasurement] = []
        self.resp: RespSupport | None = None
        self.care: dict = {}  # oral_total, crib, caffeine
        self.events: list[NoteEvent] = []

    def say(self, sentence: str) -> str:
        self.sentences.append(sentence)
        return sentence

    def table(self, html: str) -> None:
        self.blocks[len(self.sentences)] = html

    def none_reported(self, sentence: str) -> None:
        self.say(sentence + ".")
        self.brady_status, self.none_quote = "none_reported", sentence

    def html(self) -> str:
        body = "".join(self.blocks.get(i, "") + f"<p>{s}</p>" for i, s in enumerate(self.sentences))
        return f"<html><body>{body}{self.blocks.get(len(self.sentences), '')}</body></html>"

    def facts(self) -> NoteFacts:
        status = "events" if self.brady else self.brady_status
        return NoteFacts(
            author_role=_ROLES[self.role][3],
            feeds=self.feeds,
            idfs=self.idfs,
            feeding_order=self.order,
            intakes=self.intakes,
            brady_status=status,
            brady_none_quote=self.none_quote if status == "none_reported" else None,
            brady_events=self.brady,
            measurements=self.meas,
            respiratory_support=self.resp,
            events=self.events,
            **self.care,
        )


def _weights(rng: random.Random, days: int, first: bool, base: int) -> list[int]:
    w = [base + 20 * d + rng.randint(-8, 8) for d in range(days)]
    if first and days >= 5:
        w[-2] = w[-3] - rng.randint(10, 20)
        w[-1] = w[-2] - rng.randint(10, 25)
    return w


def _brady_plan(rng: random.Random, days: int) -> list[str]:
    plan = [rng.choice(("timed", "untimed", "none")) for _ in range(days)]
    forced = {FIRST_TIMED_DAY: "timed", UNTIMED_DAY: "untimed", NO_EVENTS_DAY: "none", days - 1: "timed"}
    for d, kind in forced.items():
        if 0 <= d < days:
            plan[d] = kind
    return plan


def _feed_phrase(rng: random.Random, d: int, clock: str, i: int) -> tuple[Feed, str]:
    """One nurse-charted feed; the quote is the whole sentence."""
    volume = min(5 + 2 * d + rng.randint(0, 3), 48)
    minutes = rng.choice((15, 20, 25, 30))
    phrase, milk = rng.choice(_MILKS)
    if d < 5 or (d < 10 and i % 2):
        quote = f"{clock} took {volume} mL of {phrase} by NG tube over {minutes} min"
        feed = Feed(volume_ml=volume, duration_min=minutes, route="tube", milk=milk, quote=quote)
        return feed, quote
    quote = f"{clock} took {volume} mL of {phrase} by bottle over {minutes} min"
    return Feed(volume_ml=volume, duration_min=minutes, route="bottle", milk=milk,
                quote=quote), quote


def _brady_timed(rng: random.Random, shift: str) -> list[tuple[str, str]]:
    """(clock text, stimulation phrase) pairs; night times are 0x:xx, day times 13:00-18:59."""
    n = rng.choice((1, 2))
    pool = (
        [f"0{h}:{m:02d}" for h in range(7) for m in (5, 15, 25, 40, 50)]
        if shift == "night"
        else [f"{h}:{m:02d}" for h in range(13, 19) for m in (5, 15, 25, 40, 50)]
    )
    return [(t, rng.choice(("tactile stimulation needed", "resolved on its own"))) for t in sorted(rng.sample(pool, n))]


def _nurse_note(rng, label, d, day_label, shift, kind, feeds_n, timed_override=None):
    note = _Note("nurse", label, d)
    note.sentences[0] = f"{label} nursing note, {day_label} shift, day of life {d}."
    period = "overnight" if shift == "night" else "this shift"
    prefix = "Overnight" if shift == "night" else "This shift"
    clocks = ("03:00", "06:00") if shift == "night" else ("09:00", "12:00", "15:00", "18:00")
    for i, clock in enumerate(rng.sample(clocks, feeds_n)):
        feed, quote = _feed_phrase(rng, d, clock, i)
        note.feeds.append(feed)
        note.say(quote + ".")
    count = 0
    if kind == "timed" and timed_override is not None:
        for clock, stim in timed_override:
            quote = f"{prefix}: 1 bradycardia event at {clock}, {stim}"
            note.brady.append(
                BradyEvent(count=1, time_text=clock, period_text=period,
                           stimulation="tactile" if stim.startswith("tactile") else "none", quote=quote)
            )
            note.say(quote + ".")
            count += 1
    elif kind == "untimed":
        n = rng.choice((2, 3))
        quote = f"{n} bradycardia events {period if shift == 'day' else 'this shift'}"
        note.brady.append(
            BradyEvent(count=n, time_text=None, period_text="this shift", stimulation="not_stated", quote=quote)
        )
        note.say(quote + ", resolved on their own.")
        count = n
    else:
        note.none_reported(f"No bradycardia or apnea events {period}")
    if shift == "day" and d % 3 == 0:
        q = "Pump feeding over 90 minutes"
        note.feeds.append(Feed(volume_ml=None, duration_min=90, route="not_stated",
                               milk="not_stated", quote=q))
        note.say(q + ".")
    if d >= 5:
        r, qual = rng.randint(1, 3), rng.randint(2, 4)
        note.say("Most Recent Readiness and Quality Score:")
        note.say(f"IDFS Readiness: {r}")
        note.say(f"IDFS Quality: {qual}")
        note.idfs.append(IdfsScore(readiness=r, quality=qual,
                                   quote=f"IDFS Readiness: {r} IDFS Quality: {qual}"))
    where, bed = ("open_crib", "open crib") if d >= 12 else ("isolette", "isolette")
    note.care["crib"] = Crib(type=where, quote=f"Temperature stable in the {bed}")
    note.say(f"Temperature stable in the {bed}, skin intact.")
    return note, count


def _lb_oz(grams: int) -> str:
    ounces = grams / 28.349523125
    return f"{int(ounces // 16)} lb {ounces % 16:.1f} oz"


def _shift_column_intake(note: "_Note", volume: int, grams: int) -> None:
    """I&O table variant: a header row of shifts and one NG/GT data row whose last pair
    is the 24 hour total (the sum of the three shifts)."""
    shifts = (volume * 3, volume * 3, volume * 2)
    kg = grams / 1000
    cells = [f"{ml}({ml / kg:.2f})" for ml in shifts]
    total = sum(shifts)
    total_cell = f"{total}({total / kg:.2f})"
    note.table(
        "<table><tr><th>Shift</th><th>0700-1459</th><th>1500-2259</th><th>2300-0659</th>"
        "<th>24 Hour Total</th></tr><tr><td>NG/GT(mL/kg)</td>"
        + "".join(f"<td>{c}</td>" for c in (*cells, total_cell)) + "</tr></table>"
    )
    note.intakes.append(Intake(
        total_ml_24h=total, ml_per_kg_24h=float(f"{total / kg:.2f}"),
        quote="NG/GT(mL/kg) | " + " | ".join((*cells, total_cell)),
    ))


def _md_note(rng, label, d, days, weight, plan_kind, total, patient_idx, day: date,
             last_event_day: date | None = None, intake_layout: str = "rows"):
    note = _Note("md", label, d)
    shown = weight + 40 if d == CONFLICT_DAY else weight
    if d % 2:
        q = f"Current weight: {shown / 1000:.3f} kg ({_lb_oz(shown)})"
    else:
        q = f"Weight today {shown:,} g"
    note.meas.append(NoteMeasurement(kind="weight_g", value=shown, quote=q))
    note.say(q + ".")
    note.say(f"Weight change: 0.0{rng.randint(1, 4)} kg.")
    if d % 7 == 0:
        head, length = 25.0 + d * 0.15, 36.0 + d * 0.2
        hq, lq = f"Head circumference {head:.1f} cm", f"length {length:.1f} cm"
        note.meas.append(NoteMeasurement(kind="head_cm", value=round(head, 1), quote=hq))
        note.meas.append(NoteMeasurement(kind="length_cm", value=round(length, 1), quote=lq))
        note.say(f"{hq}, {lq}.")
    if d < 6:
        mode, rq = "high_flow", "on high flow nasal cannula 4 L"
    elif d < 11:
        mode, rq = "nasal_cannula", "on nasal cannula 0.5 L"
    else:
        mode, rq = "room_air", "stable in room air"
    note.resp = RespSupport(mode=mode, quote=rq)
    note.say(f"Respiratory: {rq}.")
    if plan_kind == "none" or total == 0:
        note.none_reported("No bradycardia or apnea events in the past 24 hours")
    else:
        bq = f"{total} bradycardia events in the past 24 hours"
        note.brady.append(
            BradyEvent(count=total, time_text=None, period_text="past 24 hours", stimulation="not_stated", quote=bq)
        )
        note.say(bq + ".")
        oq = "Continues to have occasional events, self-resolved"
        note.brady.append(BradyEvent(count=None, count_stated=False, time_text=None, period_text=None,
                                     stimulation="not_stated", quote=oq, kind="standing"))
        note.say(oq + ".")
    if last_event_day is not None:  # copy-forward: the same dated line in every later note
        stamp = f"{last_event_day.month}/{last_event_day.day}"
        dq = f"Had 1 B/D requiring gentle stim {stamp}"
        note.brady.append(BradyEvent(count=1, time_text=None, event_date_text=stamp,
                                     period_text=None, stimulation="tactile", quote=dq))
        note.say(dq + ".")
    note.say("Feeds advancing as tolerated with fortified maternal milk, 140 mL/kg/day.")
    volume = min(5 + 2 * d, 48)
    oq = (f"Current Diet: Maternal milk 24 Cals/oz; EBM; NG Tube; HMF; {volume}; "
          "Infuse Over (min): 60 min")
    note.order = FeedingOrder(cal_per_oz=24, milk="mother", fortifier="hmf", route="tube",
                              volume_ml_per_feed=volume, duration_min=60, ml_per_kg_day=None,
                              interval_hours=None, quote=oq)
    note.say(oq + "; Special Instructions: none.")
    shift_ml = volume * 4
    per_kg = round(shift_ml / (shown / 1000), 1)
    total_per_kg = round(2 * shift_ml / (shown / 1000), 1)
    if intake_layout == "shift_columns":
        _shift_column_intake(note, volume, shown)
    else:
        note.table(
            "<table><tr><th>Intake</th><th>NG</th></tr>"
            f"<tr><td>Day</td><td>{shift_ml}({per_kg})</td></tr>"
            f"<tr><td>Night</td><td>{shift_ml}({per_kg})</td></tr>"
            f"<tr><td>24 Hour Total</td><td>{2 * shift_ml}({total_per_kg})</td></tr></table>"
        )
        note.intakes.append(Intake(
            total_ml_24h=2 * shift_ml, ml_per_kg_24h=total_per_kg,
            quote=f"24 Hour Total | {2 * shift_ml}({total_per_kg})",
        ))
    if d >= 8:
        ml = 8 * volume
        by_mouth = round(ml * min(0.06 * (d - 7), 0.8))
        pct = round(100 * by_mouth / ml)
        q = f"PO total past 24 hours {by_mouth} mL ({pct}%)"
        note.care["oral_total"] = OralTotal(volume_ml=by_mouth, percent=pct, period="24h", quote=q)
        note.say(q + ".")
    if d >= CAFFEINE_STOP_DAY:
        off = day - timedelta(days=d - CAFFEINE_STOP_DAY)
        stamp = f"{off.month}/{off.day}"
        q = f"Caffeine discontinued {stamp}"
        note.care["caffeine"] = Caffeine(status="stopped", date_text=stamp, quote=q)
        note.say(q + ".")
    elif d >= 1:
        q = "Continues on caffeine"
        note.care["caffeine"] = Caffeine(status="on", date_text=None, quote=q)
        note.say(q + " for apnea of prematurity.")
    if d >= days - 4:  # reworded each day, one booked date: must show once
        booked = day + timedelta(days=days + 3 - d)
        stamp = f"{booked.month}/{booked.day}"
        q = f"{('Eye exam booked for', 'ROP exam scheduled')[d % 2]} {stamp}"
        note.events.append(NoteEvent(category="test_planned", needs_followup=True, quote=q,
                                     due_text=stamp, topic="eye_exam"))
        note.say(q + ".")
    if d == 3 + patient_idx:
        q = "Started phototherapy for hyperbilirubinemia"
        note.events.append(NoteEvent(category="phototherapy", needs_followup=False, quote=q))
        note.say(q + ".")
    if d == 6 + patient_idx:
        q = "Plan: repeat head ultrasound next week and follow up the result"
        note.events.append(NoteEvent(category="test_planned", needs_followup=True, quote=q,
                                     due_text="next week", topic="head_ultrasound"))
        note.say(q + ".")
    if d == 9:
        q = "Caffeine dose increased for apnea of prematurity"
        note.events.append(NoteEvent(category="medication_change", needs_followup=False, quote=q))
        note.say(q + ".")
    if d == days - 2:
        q = "Discharge planning meeting with the family scheduled"
        note.events.append(NoteEvent(category="discharge_planning", needs_followup=False, quote=q))
        note.say(q + ".")
    return note


def _specialist(rng, label, d, role):
    note = _Note(role, label, d)
    if role == "pt":
        note.say("Positioning and gentle range of motion, handling tolerated well.")
    elif role == "ot":
        note.say("Boundaries and containment supported, calm state maintained.")
    elif role == "slp":
        v, m = rng.choice((8, 10, 12)), rng.choice((10, 15))
        q = f"took {v} mL by bottle over {m} min during the oral feeding trial"
        note.feeds.append(Feed(volume_ml=v, duration_min=m, route="bottle", milk="not_stated", quote=q))
        note.say(f"Oral motor stimulation, then {q}.")
    elif role == "music":
        note.say("Live lullaby session, infant settled with a steady breathing pattern.")
    elif role == "lactation":
        m = rng.choice((10, 15))
        q = f"Mother breastfed for {m} min with latch support"
        note.feeds.append(Feed(volume_ml=None, duration_min=m, route="breast", milk="mother", quote=q))
        note.say(q + ".")
    else:
        note.say("Reviewed intake and growth chart, continue current fortification plan.")
        q = "Plan: Continue 24 cal feeds with HMF at 150 mL/kg/day, Q3 hr"
        note.order = FeedingOrder(cal_per_oz=24, milk="not_stated", fortifier="hmf",
                                  route="not_stated", volume_ml_per_feed=None, duration_min=None,
                                  ml_per_kg_day=150, interval_hours=3, quote=q)
        note.say(q + ".")
    return note


def _obs(rid, at, category, loinc, display, value, unit, code=None, **extra) -> dict:
    cat = {"vital-signs": "Vital Signs", "laboratory": "Laboratory"}[category]
    return {
        "resourceType": "Observation",
        "id": rid,
        "status": "final",
        "category": [{"coding": [
            {"system": "http://terminology.hl7.org/CodeSystem/observation-category",
             "code": category, "display": cat}]}],
        "code": {"coding": [{"system": _LOINC, "code": loinc, "display": display}], "text": display},
        "effectiveDateTime": _iso(at),
        "valueQuantity": {"value": value, "unit": unit, "system": _UCUM, "code": code or unit},
        **extra,
    }


def _labs(key, idx, start, days) -> list[dict]:
    out = []
    high_day, low_day = 2 + idx, min(12 + idx, days - 1)

    def lab(n, d, loinc, name, value, unit, low, high, flag):
        return _obs(
            f"{key}-lab-{n}-{d:02d}", _utc(start + timedelta(days=d), 5, 30), "laboratory",
            loinc, name, value, unit,
            interpretation=[{"coding": [{"code": flag}]}],
            referenceRange=[{"low": {"value": low, "unit": unit}, "high": {"value": high, "unit": unit}}],
        )

    for d in range(days):
        if d == high_day:
            out.append(lab("bili", d, "1975-2", "Bilirubin total", 14.2, "mg/dL", 0.2, 12.0, "H"))
        elif d % 4 == 1:
            out.append(lab("bili", d, "1975-2", "Bilirubin total", 6.4, "mg/dL", 0.2, 12.0, "N"))
        if d == low_day:
            out.append(lab("hgb", d, "718-7", "Hemoglobin", 8.9, "g/dL", 10.0, 17.0, "L"))
        elif d % 6 == 0:
            out.append(lab("hgb", d, "718-7", "Hemoglobin", 13.1, "g/dL", 10.0, 17.0, "N"))
        if d % 3 == 0:
            out.append(lab("na", d, "2951-2", "Sodium", 139, "mmol/L", 135, 145, "N"))
    return out


def _patient_resources(key, label, idx, rng, start, days, plan, intake_layout="rows") -> tuple[list[dict], list[tuple[_Note, str, datetime]]]:
    res: list[dict] = [
        {"resourceType": "Patient", "id": f"{key}-pat", "name": [{"text": label}],
         "birthDate": start.isoformat(), "gender": "unknown"},
        {"resourceType": "Encounter", "id": f"{key}-enc", "status": "in-progress",
         "class": {"code": "IMP"}, "period": {"start": _iso(_utc(start, 0, 5))}},
    ]
    weights = _weights(rng, days, idx == 0, 1150 + 40 * idx)
    for d in range(days):
        day = start + timedelta(days=d)
        res.append(_obs(f"{key}-wt-{d:02d}", _utc(day, 6), "vital-signs", "29463-7",
                        "Body weight", weights[d], "g"))
        for h, tag in ((6, "a"), (18, "b")):
            at = _utc(day, h, 10)
            res += [
                _obs(f"{key}-hr-{d:02d}{tag}", at, "vital-signs", "8867-4", "Heart rate",
                     rng.randint(138, 172), "/min"),
                _obs(f"{key}-rr-{d:02d}{tag}", at, "vital-signs", "9279-1", "Respiratory rate",
                     rng.randint(38, 62), "/min"),
                _obs(f"{key}-sp-{d:02d}{tag}", at, "vital-signs", "2708-6", "Oxygen saturation",
                     rng.randint(93, 99), "%"),
                _obs(f"{key}-tp-{d:02d}{tag}", at, "vital-signs", "8310-5", "Body temperature",
                     round(rng.uniform(36.5, 37.3), 1), "Cel"),
            ]
        if d % 7 == 3:
            res.append(_obs(f"{key}-hc-{d:02d}", _utc(day, 7), "vital-signs", "9843-4",
                            "Head circumference", round(25.0 + d * 0.15, 1), "cm"))
            res.append(_obs(f"{key}-ln-{d:02d}", _utc(day, 7), "vital-signs", "8302-2",
                            "Body length", round(36.0 + d * 0.2, 1), "cm"))
    res += _labs(key, idx, start, days)

    notes: list[tuple[_Note, str, datetime]] = []  # (note, doc id, written time)
    last_event_day: date | None = None
    for d in range(days):
        day = start + timedelta(days=d)
        kind = plan[d]
        if d == ONLY_THERAPY_DAY:
            notes.append((_specialist(rng, label, d, "pt"), f"{key}-doc-{d:02d}-pt", _utc(day, 13)))
            continue
        night_times = _brady_timed(rng, "night") if kind == "timed" else None
        if d == FIRST_TIMED_DAY:  # the clock-time form from the spec, always present
            night_times = [("02:15", "tactile stimulation needed"), *(night_times or [])[:1]]
            night_times = sorted(dict(night_times).items())
        day_times = _brady_timed(rng, "day") if kind == "timed" and rng.random() < 0.3 else None
        night, n1 = _nurse_note(rng, label, d, "night", "night", kind, 2, night_times)
        day_note, n2 = _nurse_note(rng, label, d, "day", "day", "timed" if day_times else "none", 3, day_times)
        if kind == "untimed":
            night, n1 = _nurse_note(rng, label, d, "night", "night", "untimed", 2)
        total = n1 + n2
        if kind != "none" and total > 0:
            last_event_day = day
        md = _md_note(rng, label, d, days, weights[d], kind, total, idx, day, last_event_day,
                      intake_layout)
        notes += [
            (night, f"{key}-doc-{d:02d}-n1", _utc(day, 7, 15)),
            (md, f"{key}-doc-{d:02d}-md", _utc(day, 10, 30)),
            (day_note, f"{key}-doc-{d:02d}-n2", _utc(day, 19, 15)),
        ]
        role = _ROTATION[d % 6]
        notes.append((_specialist(rng, label, d, role), f"{key}-doc-{d:02d}-{role}", _utc(day, 13)))
    return res, notes


def _doc_resources(key, notes) -> tuple[list[dict], dict[str, NoteFacts]]:
    res, facts = [], {}
    for note, doc_id, at in notes:
        html = note.html()
        text = html_to_text(html)
        facts[hashlib.sha256(text.encode()).hexdigest()] = note.facts()
        code, display, type_label, _ = _ROLES[note.role]
        bid = f"{doc_id}-bin"
        res.append({
            "resourceType": "DocumentReference", "id": doc_id, "status": "current",
            "type": {"coding": [{"display": type_label}]},
            "date": _iso(at),
            "context": {"extension": [{"valueCodeableConcept": {"coding": [
                {"system": _NUCC, "code": code, "display": display}]}}]},
            "content": [{"attachment": {"contentType": "text/html", "url": f"Binary/{bid}"}}],
        })
        res.append({
            "resourceType": "Binary", "id": bid, "contentType": "text/html",
            "data": base64.b64encode(html.encode()).decode(),
        })
    return res, facts


def generate_stay(
    seed: int = 1,
    days: int = 19,
    patient_keys: tuple[str, ...] = ("twin_a", "twin_b"),
    end_date: date = FAKE_END_DATE,
    intake_layout: str = "rows",
) -> SyntheticStay:
    """A deterministic invented stay. `end_date` is the last day; birth is `days - 1` earlier.
    intake_layout "rows" (default: a "24 Hour Total | A(B)" row) or "shift_columns" (a
    shift header row above one NG/GT data row whose last pair is the total)."""
    rng = random.Random(seed)
    start = end_date - timedelta(days=days - 1)
    resources: dict[str, list[dict]] = {}
    facts: dict[str, NoteFacts] = {}
    patients = []
    for idx, key in enumerate(patient_keys):
        label = f"Twin {chr(ord('A') + idx)}"
        plan = _brady_plan(rng, days)
        res, notes = _patient_resources(key, label, idx, rng, start, days, plan, intake_layout)
        docs, f = _doc_resources(key, notes)
        resources[key] = res + docs
        facts.update(f)
        patients.append(PatientConfig(key=key, label=label, birth_date=start, ga_weeks=29, ga_days=4))
    return SyntheticStay(resources=resources, facts=facts, patients=tuple(patients))
