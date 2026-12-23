"""`nicu brady-trace`: how the tracker read each brady row of one local day.

Prints note quotes. For your own reading only; do not paste into an AI tool unless you chose to.

This is the one command that prints note text (quotes), by design: it exists so the owner
can read, locally, why a day shows the number it shows. It opens the database read-only
and writes nothing. Every other command stays counts-only.
"""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from nicu.derive import brady
from nicu.extract.quotes import explain_brady
from nicu.extract.schema import InvalidFacts, parse_facts

PRIVACY_LINE = (
    "Prints note quotes. For your own reading only; do not paste into an AI tool unless you "
    "chose to."
)

_WHY = {
    brady.FLAG_COUNT: "the largest stated count of one note for the day",
    brady.FLAG_SOME: "an event row for the day has no stated count",
    brady.FLAG_NONE: "a note of the day states none for the whole day",
    brady.FLAG_STANDING: "only a general 'occasional events' remark; not an event and not a zero",
    brady.FLAG_NONE_PARTIAL: "none stated for one shift or part of the day only; not a zero",
}


def _treatment(r: brady.TracedRow, day: date) -> str:
    if r.treatment == "undatable":
        return "ignored: undatable"
    if r.treatment == "standing":
        return "not an event: a general remark"
    if r.treatment == "no_count":
        return "ignored: no event count"
    if r.treatment == "copy-forward":
        if r.note_day == day:
            return "ignored: copy-forward"
        return f"counted on {day} (copy-forward from a later note)" if r.day == day \
            else f"attributed to {r.day}"
    if r.day == day:
        label = f"counted on {day}"
        return label if r.note_day == day else f"{label} (from the note of {r.note_day})"
    return f"attributed to {r.day}"


def _why(flag: str, rows: list[brady.TracedRow]) -> str:
    blocked = any(r.excluded and r.treatment != "undatable" for r in rows)
    if flag == brady.FLAG_NOT_STATED:
        return ("an event row with a period over 24 h blocks a zero" if blocked
                else "no counted row and no whole-day none")
    return _WHY[flag]


def _row_fields(count, stated, date_text, period_text, time_text) -> str:
    return (f"count={count} count_stated={bool(stated) if stated is not None else None} "
            f"event_date_text={date_text} period_text={period_text} time_text={time_text}")


def _raw_facts(conn, key: str, doc_id: str):
    row = conn.execute(
        "SELECT f.raw_json, n.text FROM note_facts f JOIN notes n ON n.patient_key=f.patient_key"
        " AND n.doc_id=f.doc_id AND n.doc_version=f.doc_version"
        " WHERE f.patient_key=? AND f.doc_id=? AND f.status='ok' AND f.raw_json IS NOT NULL"
        " AND n.text IS NOT NULL ORDER BY f.created_at DESC LIMIT 1", (key, doc_id)).fetchone()
    if row is None:
        return None
    try:
        return parse_facts(row[0]), row[1]
    except InvalidFacts:
        return None


def _dropped_lines(conn, key: str, doc_id: str) -> list[str]:
    found = _raw_facts(conn, key, doc_id)
    if found is None:
        return []
    facts, text = found
    rows, status = explain_brady(facts, text)
    out = []
    for item, reason in rows:
        if reason is not None:
            out.append(f"    dropped row: {_row_fields(item.count, item.count_stated, item.event_date_text, item.period_text, item.time_text)}"
                       f" | reason={reason}")
            out.append(f"      quote: {item.quote}")
    if status is not None:
        out.append(f"    dropped status: brady_status={facts.brady_status} | reason={status}")
        if facts.brady_none_quote:
            out.append(f"      none quote: {facts.brady_none_quote}")
    return out


def build_trace(conn, key: str, tz: str, day: date, now: datetime | None = None,
                show_dropped: bool = False) -> str:
    zone = ZoneInfo(tz)
    end_of_day = datetime.combine(day + timedelta(days=1), time(0), tzinfo=zone)
    now = max(now or datetime.now(UTC), end_of_day.astimezone(UTC))
    notes, rows, inner = brady.trace(conn, key, tz, now)
    flag, count = brady.day_flag(inner, day)
    day_rows = [r for r in rows if r.day == day]
    doc_ids = sorted(
        (d for d, n in notes.items() if n.day == day or any(r.doc_id == d and r.day == day for r in rows)),
        key=lambda d: notes[d].written,
    )
    lines = [PRIVACY_LINE, f"patient {key}, local day {day} ({tz})"]
    for doc_id in doc_ids:
        n = notes[doc_id]
        meta = conn.execute("SELECT type_label FROM notes WHERE patient_key=? AND doc_id=?",
                            (key, doc_id)).fetchone()
        st = conn.execute("SELECT status, quote FROM brady_status WHERE patient_key=? AND doc_id=?",
                          (key, doc_id)).fetchall()
        status = ",".join(str(r[0]) for r in st) or "none"
        lines.append(
            f"note: type={meta[0] if meta else None} | role={n.role} | written="
            f"{n.written.astimezone(zone).strftime('%Y-%m-%d %H:%M')} | brady_status={status}")
        for r in st:
            if r[0] == brady.NONE_REPORTED and r[1]:
                scope = "partial" if brady.none_scope(r[1])[0] else "whole day"
                lines.append(f"  none quote ({scope}): {r[1]}")
        for r in (r for r in rows if r.doc_id == doc_id):
            how = _treatment(r, day)
            if r.excluded:
                how += " (excluded: period over 24 h)"
            lines.append("  " + _row_fields(r.count, r.count_stated, r.event_date_text,
                                            r.period_text, r.time_text) + f" | {how}")
            lines.append(f"    quote: {r.quote}")
        if show_dropped:
            dropped = _dropped_lines(conn, key, doc_id)
            if dropped:
                lines.append("  dropped by the guard (pre-guard rows from raw_json):")
                lines.extend(dropped)
    if not doc_ids:
        lines.append("no contributing notes")
    shown = "not stated" if count is None else count
    lines.append(f"day flag: {flag} (count {shown}): {_why(flag, day_rows)}")
    return "\n".join(lines)


__all__ = ["PRIVACY_LINE", "build_trace"]
