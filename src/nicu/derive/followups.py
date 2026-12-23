"""Follow-up items from flagged labs, note events and a computed weight rule.

Labels are built only from fixed tables and sanitized lab display names; quote text
lives on FollowUp.quote (note items only) and never enters a label. Review state is in
followup_review, which no rebuild clears, so dedupe keys must be stable:

- labs:<patient_key>:<local date>:<sha1(sorted lab ids)[:10]>   (all flagged labs of one
  local day are ONE item; a lab id is resource_id, else "<code>@<at>"). A new flagged lab
  later that day changes the key, so it is a new unreviewed item; the old key's review
  row is simply no longer used.
- note:<patient_key>:<category>:<sha1(first 80 chars of the normalized quote)[:12]>
  (quotenorm: lowercase, whitespace collapsed, edge punctuation stripped, digits kept),
  so trivial span differences between notes give one item. Copy-forward text repeated in later notes is one
  item: `at` is the first note time it was seen, `last_seen_at` the latest, and
  source_ref/quote come from that latest note. Stable across amendments and rebuilds
  while the quote stays the same.
- note:<patient_key>:topic:<topic>:<due date or "undated">  (facts-v4 rows whose topic is one
  specific test, SPECIFIC_TOPICS): every mention of that test is one item however it is
  worded; an undated mention joins the latest dated one still to come. Reviews made under
  the quote key of any of its mentions still count.
- calc:<patient_key>:weight_down:<local date the decline run started>

followup_review is keyed by dedupe_key alone, so every key carries the patient key to
keep twins apart.

Lab labels: "Labs flagged: <up to 5 distinct sanitized names>, +N more" without the
high/low direction; a day with an HH or LL flag reads "Critical lab flagged: ...".

Visibility (`visible`): lab days only for the last 3 local days (FollowUp.visible_until,
set by compute in the configured zone); unreviewed note items only while a note of the
last 3 days still contains them (last_seen_at); reviewed items disappear 3 days after
review. Computed items stay until reviewed. A note item whose quote names an upcoming date
(nicu.derive.duedate) stays through that date even when reviewed ("seen" is not "done") or no
longer repeated; the same dated quote under several categories shows once, as reviewed when
any copy was.
"""

import hashlib
import html
import re
import sqlite3
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from nicu.derive.duedate import DueDate, find_due
from nicu.derive.growth import daily_points
from nicu.derive.quotenorm import normalize_quote
from nicu.derive.timeutil import local_day, today

REVIEWED_VISIBLE_DAYS = 3
NOTE_VISIBLE_DAYS = 3  # unreviewed note items: hidden once absent from notes this long
LAB_VISIBLE_DAYS = 3  # lab days: today and the two local days before
LAB_LABEL_NAMES = 5
QUOTE_KEY_CHARS = 80
WEIGHT_DOWN_MIN_POINTS = (
    3  # three days, each lower than the previous = down two days in a row
)

CATEGORY_LABELS: dict[str, str] = {
    "respiratory_change": "Breathing support changed",
    "infection_workup": "Infection workup mentioned",
    "antibiotics": "Antibiotics mentioned",
    "medication_change": "Medication changed",
    "transfusion": "Transfusion mentioned",
    "new_diagnosis": "New diagnosis mentioned",
    "procedure": "Procedure mentioned",
    "imaging_result": "Imaging result mentioned",
    "test_planned": "Test planned",
    "family_meeting": "Family meeting mentioned",
    "discharge_planning": "Discharge planning mentioned",
    "phototherapy": "Phototherapy mentioned",
    "other": "Note flagged for follow-up",
}

TOPIC_LABELS: dict[str, str] = {
    "eye_exam": "Eye exam",
    "head_ultrasound": "Head ultrasound",
    "hearing_screen": "Hearing screen",
    "newborn_screen": "Newborn screen",
    "car_seat": "Car seat test",
    "heart_screen": "Heart screen (CCHD)",
    "immunization": "Immunization",
    "blood_test": "Blood test",
    "imaging": "Imaging",
    "consult": "Specialist consult",
    "clinic_visit": "Clinic visit",
    "lactation": "Lactation visit",
    "meeting": "Care meeting",
}
# Topics that name one test, so differently worded mentions are the same item.
SPECIFIC_TOPICS = frozenset({"eye_exam", "head_ultrasound", "hearing_screen", "newborn_screen",
                             "car_seat", "heart_screen"})

_LAB_FLAGS = ("H", "HH", "L", "LL", "A")
_CRITICAL = frozenset({"HH", "LL"})
_SAFE_NAME = re.compile(r"[A-Za-z0-9 ,/&()\-.]{1,60}")
_NO_NAME = "(name unavailable)"


@dataclass(frozen=True)
class FollowUp:
    """One follow-up item. repr/str never show the quote (free text from a note)."""

    dedupe_key: str
    source: Literal["lab", "note", "computed"]
    category: str
    label: str
    at: str
    source_ref: str
    quote: str | None
    reviewed: bool
    reviewed_by: str | None
    reviewed_at: str | None
    last_seen_at: str | None = None  # note items: latest note containing it; labs: latest lab
    visible_until: str | None = None  # lab days: UTC instant the day leaves the 3-day window
    due: DueDate | None = None  # note items: the upcoming date the quote names
    keep_until: str | None = None  # UTC instant the due date ends (configured zone)
    topic: str | None = None  # note items read by facts-v4
    old_keys: tuple[str, ...] = ()  # quote keys of its mentions, for reviews made before topics

    def __repr__(self) -> str:
        return (f"FollowUp(dedupe_key={self.dedupe_key!r}, source={self.source!r}, "
                f"category={self.category!r}, at={self.at!r}, reviewed={self.reviewed!r}, "
                "quote=<hidden>)")  # fmt: skip

    __str__ = __repr__


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


def _instant(ts: str) -> datetime:
    return _utc(datetime.fromisoformat(ts))


def _lab_items(conn: sqlite3.Connection, key: str, tz: str) -> list[FollowUp]:
    days: dict[date, list[sqlite3.Row]] = {}
    rows = conn.execute(
        "SELECT resource_id, code, name, flag, at FROM labs WHERE patient_key=? AND flag IN "
        f"({','.join('?' * len(_LAB_FLAGS))}) ORDER BY at",
        (key, *_LAB_FLAGS),
    )
    for r in rows:
        days.setdefault(local_day(r["at"], tz), []).append(r)
    zone = ZoneInfo(tz)
    out = []
    for day, labs in days.items():
        names: list[str] = []
        for r in labs:
            name = r["name"] if r["name"] and _SAFE_NAME.fullmatch(r["name"]) else _NO_NAME
            if name not in names:
                names.append(name)
        shown = ", ".join(names[:LAB_LABEL_NAMES])
        if len(names) > LAB_LABEL_NAMES:
            shown += f", +{len(names) - LAB_LABEL_NAMES} more"
        critical = any(r["flag"] in _CRITICAL for r in labs)
        label = ("Critical lab flagged: " if critical else "Labs flagged: ") + shown
        last = max((r["at"] for r in labs), key=_instant)
        ids = sorted({r["resource_id"] or f"{r['code']}@{r['at']}" for r in labs})
        digest = hashlib.sha1(",".join(ids).encode()).hexdigest()[:10]
        until = datetime.combine(day + timedelta(days=LAB_VISIBLE_DAYS), time(), zone)
        out.append(
            FollowUp(
                f"labs:{key}:{day.isoformat()}:{digest}", "lab", "lab_flag", label, last,
                day.isoformat(), None, False, None, None,
                last_seen_at=last, visible_until=until.astimezone(UTC).isoformat(),
            )
        )  # fmt: skip
    return out


def quote_key(quote: str | None) -> str:
    """12 hex of sha1 over the first QUOTE_KEY_CHARS characters of the normalized quote."""
    norm = normalize_quote(quote)[:QUOTE_KEY_CHARS]
    return hashlib.sha1(norm.encode()).hexdigest()[:12]


def _quote_keys(key: str, quote: str | None) -> list[str]:
    """Every key a note quote may have been reviewed under: any category, and stored with or
    without HTML entities ("&lt;")."""
    texts = {quote_key(quote), quote_key(html.escape(quote or "", quote=False))}
    return [f"note:{key}:{cat}:{t}" for cat in CATEGORY_LABELS for t in sorted(texts)]


def _due(r: sqlite3.Row, tz: str) -> DueDate | None:
    day = local_day(r["at"], tz)
    in_quote = find_due(r["quote"], day)
    if r["topic"] is None:  # read before facts-v4: the quote is all there is
        return in_quote
    due = find_due(r["due_text"], day)
    # the quote keeps "week of" when the date text does not
    return in_quote if due and in_quote and due.day == in_quote.day else due


def _groups(rows, key: str, tz: str) -> dict[str, list[tuple[sqlite3.Row, DueDate | None]]]:
    """Note rows by dedupe key (module docstring), oldest mention first."""
    out: dict[str, list] = {}
    specific: dict[str, list] = {}
    for r in sorted(rows, key=lambda r: (_instant(r["at"]), r["doc_id"])):
        if r["topic"] in SPECIFIC_TOPICS:
            specific.setdefault(r["topic"], []).append((r, _due(r, tz)))
        else:
            k = f"note:{key}:{r['category']}:{quote_key(r['quote'])}"
            out.setdefault(k, []).append((r, _due(r, tz)))
    for topic, mentions in specific.items():
        dues = sorted({d.day for _, d in mentions if d})
        for r, d in mentions:
            seen = local_day(r["at"], tz)
            later = [x for x in dues if x >= seen]
            day = d.day if d else (later[-1] if later else None)
            k = f"note:{key}:topic:{topic}:{day.isoformat() if day else 'undated'}"
            out.setdefault(k, []).append((r, d))
    return out


def _note_items(conn: sqlite3.Connection, key: str, tz: str) -> list[FollowUp]:
    rows = conn.execute(
        "SELECT doc_id, at, category, quote, due_text, topic FROM note_events "
        "WHERE patient_key=? AND needs_followup=1 AND at IS NOT NULL AND category IS NOT NULL",
        (key,),
    )
    out = []
    for dedupe_key, group in _groups(rows, key, tz).items():
        first, latest = group[0][0], group[-1][0]
        cat, topic = first["category"], latest["topic"]
        label = TOPIC_LABELS.get(topic) or CATEGORY_LABELS.get(cat, CATEGORY_LABELS["other"])
        # "week of 12/28" beats "12/28": the item must not end before the exam happens
        due = max((d for _, d in group if d), key=lambda d: d.last_day, default=None)
        dated = next((r for r, d in reversed(group) if d), latest)  # the quote that holds the date
        end = due and datetime.combine(due.last_day + timedelta(days=1), time(), ZoneInfo(tz))
        out.append(
            FollowUp(
                dedupe_key, "note", cat, label, first["at"], dated["doc_id"],
                dated["quote"], False, None, None, last_seen_at=latest["at"],
                due=due, keep_until=end.astimezone(UTC).isoformat() if end else None, topic=topic,
                old_keys=tuple(dict.fromkeys(k for r, _ in group for k in (
                    _quote_keys(key, r["quote"]) if topic in SPECIFIC_TOPICS
                    else [f"note:{key}:{cat}:{quote_key(html.escape(r['quote'] or '', quote=False))}"]))),
            )
        )  # fmt: skip
    return out


def _weight_items(
    conn: sqlite3.Connection, key: str, tz: str, now: datetime
) -> list[FollowUp]:
    pts = daily_points(conn, key, "weight_g", tz, today(now, tz))
    run = 1  # length of the trailing strictly-decreasing run
    for i in range(len(pts) - 1, 0, -1):
        if pts[i].value < pts[i - 1].value:
            run += 1
        else:
            break
    if run < WEIGHT_DOWN_MIN_POINTS:
        return []
    start, last = pts[-run], pts[-1]
    day = local_day(start.at, tz).isoformat()
    return [
        FollowUp(
            f"calc:{key}:weight_down:{day}", "computed", "weight_down",
            "Weight down two days in a row", last.at, "growth", None, False, None, None,
        )
    ]  # fmt: skip


def compute(
    conn: sqlite3.Connection, key: str, tz: str, now: datetime
) -> list[FollowUp]:
    """All follow-ups for a patient, newest first, with review state applied.

    Old unreviewed items are still returned; visibility policy belongs to the caller.
    """
    items = (
        _lab_items(conn, key, tz)
        + _note_items(conn, key, tz)
        + _weight_items(conn, key, tz, now)
    )
    review = {
        r["dedupe_key"]: r
        for r in conn.execute(
            "SELECT dedupe_key, reviewed_by, reviewed_at FROM followup_review WHERE patient_key=?",
            (key,),
        )
    }
    out = []
    for it in items:
        r = next((review[k] for k in (it.dedupe_key, *it.old_keys) if k in review), None)
        if r is not None:
            it = replace(
                it,
                reviewed=True,
                reviewed_by=r["reviewed_by"],
                reviewed_at=r["reviewed_at"],
            )
        out.append(it)
    out.sort(key=lambda i: (i.at, i.dedupe_key), reverse=True)
    return out


def mark_reviewed(
    conn: sqlite3.Connection, dedupe_key: str, patient_key: str, by: str, at: datetime
) -> None:
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO followup_review (dedupe_key, patient_key, reviewed_by, "
            "reviewed_at) VALUES (?,?,?,?)",
            (dedupe_key, patient_key, by, _utc(at).isoformat()),
        )


def _upcoming(i: FollowUp, now: datetime) -> bool:
    return i.keep_until is not None and now < _instant(i.keep_until)


def _merge_dated(items: list[FollowUp], now: datetime) -> list[FollowUp]:
    """One item per upcoming date and quote: a reviewed copy wins, else the first listed."""
    best: dict[tuple, FollowUp] = {}
    for i in items:
        if _upcoming(i, now):
            k = (i.due, quote_key(i.quote))
            if k not in best or (i.reviewed and not best[k].reviewed):
                best[k] = i
    kept = {i.dedupe_key for i in best.values()}
    return [i for i in items if not _upcoming(i, now) or i.dedupe_key in kept]


def visible(items: list[FollowUp], now: datetime) -> list[FollowUp]:
    """Apply the visibility rules (module docstring). Order is kept."""
    now = _utc(now)
    items = _merge_dated(items, now)
    reviewed_cutoff = now - timedelta(days=REVIEWED_VISIBLE_DAYS)
    note_cutoff = now - timedelta(days=NOTE_VISIBLE_DAYS)
    out = []
    for i in items:
        if i.visible_until is not None and now >= _instant(i.visible_until):
            continue
        if _upcoming(i, now):
            pass
        elif i.reviewed:
            if i.reviewed_at is not None and _instant(i.reviewed_at) < reviewed_cutoff:
                continue
        elif (
            i.source == "note"
            and i.last_seen_at is not None
            and _instant(i.last_seen_at) < note_cutoff
        ):
            continue
        out.append(i)
    return out
