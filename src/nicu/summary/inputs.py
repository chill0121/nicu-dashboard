"""What the summary model is given for one patient (see spec section 11.2).

1. the verified timeline for the whole stay (nicu.summary.timeline);
2. the full text of notes written in the last `recent_days` days, every discipline,
   newest physician note first, then the others newest first;
3. the first physician note and the latest dietitian note, when they are not already in 2
   (the field is None when the note is already in recent_notes, so no note appears twice).

Every source is new, current or earlier (SummaryInputs.new_refs and current_refs):
- new: a note written, or a value charted or first written, after `since` (the end of the last
  earlier day's summary; one day ago without one). Day-long items (brady) from that day on.
- current: the recent notes, the latest dietitian note, and timeline items that fall in or are
  still repeated in the recent days, or are the newest of their kind.
- earlier: everything else, such as the first physician note.

Only this patient's notes are read. A note is cut at MAX_NOTE_CHARS with a visible marker.
est_tokens is ceil(characters / 4) over the timeline lines and the included note texts.
"""

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from math import ceil
from zoneinfo import ZoneInfo

from nicu.summary.timeline import TimelineItem, build_timeline

__all__ = ["MAX_NOTE_CHARS", "NoteInput", "SummaryInputs", "build_inputs"]

MAX_NOTE_CHARS = 12_000
TRUNCATION_MARKER = f"\n[note truncated at {MAX_NOTE_CHARS} characters]"
NOT_STATED = "not stated"


@dataclass(frozen=True)
class NoteInput:
    ref: str  # "note:<doc_id>"
    written_local: str
    type_label: str
    role_label: str
    text: str

    def __repr__(self) -> str:
        return f"NoteInput(ref={self.ref!r}, chars={len(self.text)})"  # text never shown

    __str__ = __repr__


@dataclass(frozen=True)
class SummaryInputs:
    timeline: list[TimelineItem]
    recent_notes: list[NoteInput]
    first_physician_note: NoteInput | None
    latest_dietitian_note: NoteInput | None
    through_note_at: str | None  # newest note time (UTC ISO), None without notes
    est_tokens: int
    since: str | None = None  # UTC ISO: "new" starts after this
    new_refs: frozenset[str] | None = None  # None: not worked out, so not checked
    current_refs: frozenset[str] | None = None

    def status(self, ref: str) -> str:
        if ref in (self.new_refs or ()):
            return "new"
        return "current" if self.current_refs is None or ref in self.current_refs else "earlier"

    def notes(self) -> list[NoteInput]:
        """Every included note once: recent, then the first physician and latest dietitian."""
        extra = [n for n in (self.first_physician_note, self.latest_dietitian_note) if n]
        return [*self.recent_notes, *extra]


def _instant(ts: str | None) -> datetime | None:
    try:
        dt = datetime.fromisoformat(ts) if ts else None
    except ValueError:
        return None
    if dt is None:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _is_physician(code: str | None, visit_role: str | None) -> bool:
    return bool(visit_role and visit_role.startswith("physician")) or bool(
        code and code.startswith("20")  # NUCC allopathic and osteopathic physicians
    )


def _is_dietitian(code: str | None, visit_role: str | None) -> bool:
    return visit_role == "dietitian" or bool(code and code.startswith("133V"))


def _visit_roles(conn, key: str) -> dict[str, str]:
    return {
        r["doc_id"]: r["role"]
        for r in conn.execute(
            "SELECT doc_id, role FROM visits WHERE patient_key=? AND role IS NOT NULL "
            "AND role NOT IN ('', 'other', 'not_stated', 'unknown') ORDER BY rowid",
            (key,),
        )
    }


def _truncate(text: str) -> str:
    return text if len(text) <= MAX_NOTE_CHARS else text[:MAX_NOTE_CHARS] + TRUNCATION_MARKER


def build_inputs(
    conn: sqlite3.Connection, key: str, tz: str, now: datetime, recent_days: int,
    since: datetime | None = None,
) -> SummaryInputs:
    now = now.astimezone(UTC) if now.tzinfo else now.replace(tzinfo=UTC)
    zone = ZoneInfo(tz)
    roles = _visit_roles(conn, key)
    start = now - timedelta(days=recent_days)
    rows = []
    for r in conn.execute(
        "SELECT doc_id, written_at, type_label, api_role_code, api_role_label, text FROM notes "
        "WHERE patient_key=? AND text IS NOT NULL AND text != ''", (key,)
    ):
        at = _instant(r["written_at"])
        if at is not None and at <= now:
            rows.append((at, r["doc_id"], r, roles.get(r["doc_id"])))
    rows.sort(key=lambda x: (x[0], x[1]))  # oldest first

    def note(row) -> NoteInput:
        at, doc_id, r, visit_role = row
        role = r["api_role_label"] or (visit_role.replace("_", " ").capitalize() if visit_role
                                       else NOT_STATED)
        return NoteInput(
            ref=f"note:{doc_id}",
            written_local=at.astimezone(zone).strftime("%Y-%m-%d %H:%M"),
            type_label=r["type_label"] or "Note",
            role_label=role,
            text=_truncate(r["text"]),
        )

    def physician(row) -> bool:
        return _is_physician(row[2]["api_role_code"], row[3])

    window = [x for x in rows if x[0] >= start]
    window.sort(key=lambda x: (x[0], x[1]), reverse=True)  # newest first
    lead = next((x for x in window if physician(x)), None)  # newest physician note leads
    if lead is not None:
        window.remove(lead)
        window.insert(0, lead)
    in_window = {x[1] for x in window}
    first_md = next((x for x in rows if physician(x)), None)
    last_diet = next((x for x in reversed(rows) if _is_dietitian(x[2]["api_role_code"], x[3])), None)

    timeline = build_timeline(conn, key, tz, now)
    inputs = SummaryInputs(
        timeline=timeline,
        recent_notes=[note(x) for x in window],
        first_physician_note=note(first_md) if first_md and first_md[1] not in in_window else None,
        latest_dietitian_note=note(last_diet) if last_diet and last_diet[1] not in in_window
        else None,
        through_note_at=rows[-1][0].isoformat() if rows else None,
        est_tokens=0,
    )
    since = since.astimezone(UTC) if since else now - timedelta(days=1)
    day0, recent0 = since.astimezone(zone).date(), start.astimezone(zone).date()

    def is_new(i: TimelineItem) -> bool:
        at = _instant(i.at)
        return at > since if at else i.day >= day0

    new = {i.ref for i in timeline if is_new(i)} | {f"note:{x[1]}" for x in window if x[0] > since}
    current = new | {i.ref for i in timeline if i.latest or (i.last_day or i.day) >= recent0}
    current |= {f"note:{x[1]}" for x in window}
    if inputs.latest_dietitian_note:
        current.add(inputs.latest_dietitian_note.ref)
    chars = sum(len(i.text) for i in timeline) + sum(len(n.text) for n in inputs.notes())
    return SummaryInputs(**{**inputs.__dict__, "est_tokens": ceil(chars / 4), "since": since.isoformat(),
                            "new_refs": frozenset(new), "current_refs": frozenset(current)})
