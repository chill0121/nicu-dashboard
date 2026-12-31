"""The intake table in the doctors' notes, read by code: how much each 8 h shift and each
7 AM to 7 AM day took by mouth, out of everything given.

    Date | 03/04/31 0700 - 03/05/31 0659 | 03/05/31 0700 - 03/06/31 0659
    Shift | 0700-1459 | 1500-2259 | 2300-0659 | 24 Hour Total | 0700-1459 | ...
    P.O.(mL/kg) | 60(20) | 30(10) | 30(10) | 120(40) | 25(8.3) | | | 25(8.3)
    Shift Total(mL/kg) | 120(40) | ...

A cell counts only when every row lines up with the header. A day counts only when it was over
when the note was written and its night shift is filled in: until then its total is a part.
"""

import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from nicu.derive.visits import NAIVE_NOTE_TIME, aware_utc

MAX_ML_PER_KG_DAY = 250  # more is a charting slip
_SPAN = re.compile(r"(\d{2}/\d{2}/\d{2}) \d{4} ?- ?(\d{2}/\d{2}/\d{2}) \d{4}")
_SHIFT = re.compile(r"(\d{2})\d{2} ?- ?\d{4}")
_CELL = re.compile(r"(\d+(?:\.\d+)?)(?: ?\((\d+(?:\.\d+)?)\))?")
_DAY_TOTAL = "24 hour total"
_NIGHT = 23


@dataclass(frozen=True)
class ShiftIntake:
    start: datetime
    end: datetime  # the note's time while the shift is still running
    by_mouth_ml: float
    total_ml: float
    running: bool
    doc_id: str = ""


@dataclass(frozen=True)
class IntakeTable:
    days: dict[date, tuple[float, float]]  # day -> (by mouth, total)
    shifts: list[ShiftIntake]  # oldest first


def _cells(line: str) -> list[str]:
    return [" ".join(c.split()) for c in line.split("|")]


def _number(cell: str) -> float | None:
    m = _CELL.fullmatch(cell)
    if m is None or (m[2] and float(m[2]) > MAX_ML_PER_KG_DAY):
        return None
    return float(m[1])


def read_table(text: str, written: datetime, tz: str) -> IntakeTable | None:
    """The first intake table of a note; None when there is none or its rows do not line up."""
    lines = [_cells(x) for x in text.splitlines() if "|" in x]
    top = next((n for n, c in enumerate(lines[:-1]) if c[0].lower() == "date" and len(c) > 1
                and all(_SPAN.fullmatch(x) for x in c[1:]) and lines[n + 1][0].lower() == "shift"), None)
    if top is None:
        return None
    spans, heads = lines[top][1:], lines[top + 1][1:]
    if sum(h.lower() == _DAY_TOTAL for h in heads) != len(spans) or heads[-1].lower() != _DAY_TOTAL:
        return None
    body = lines[top + 2:]
    mouth = next((n for n, c in enumerate(body) if re.match(r"p\.?o\b", c[0], re.IGNORECASE)), None)
    if mouth is None:
        return None
    total = next((c for c in body[mouth + 1:] if c[0].lower().startswith("shift total")), None)
    if total is None or len(body[mouth]) != len(heads) + 1 or len(total) != len(heads) + 1:
        return None
    zone, days, shifts = ZoneInfo(tz), {}, []
    span, night = 0, False
    for head, po, given in zip(heads, map(_number, body[mouth][1:]), map(_number, total[1:]), strict=True):
        ok = po is not None and given is not None and 0 < given and po <= given
        try:
            day = datetime.strptime(_SPAN.fullmatch(spans[span])[2], "%m/%d/%y").date() - timedelta(days=1)
        except ValueError:
            return None
        if head.lower() == _DAY_TOTAL:
            over = datetime(day.year, day.month, day.day, 7, tzinfo=zone) + timedelta(days=1)
            if ok and night and written >= over:
                days[day] = (po, given)
            span, night = span + 1, False
            continue
        m = _SHIFT.fullmatch(head)
        if m is None or int(m[1]) > _NIGHT:
            return None
        night = int(m[1]) == _NIGHT and ok
        start = datetime(day.year, day.month, day.day, int(m[1]), tzinfo=zone)
        if ok and start < written:
            end = start + timedelta(hours=8)
            shifts.append(ShiftIntake(start, min(end, written), po, given, written < end))
    return IntakeTable(days, shifts)


@dataclass(frozen=True)
class DayIntake:
    by_mouth_ml: float
    total_ml: float
    at: str
    doc_id: str

    @property
    def percent(self) -> float:
        return round(100 * self.by_mouth_ml / self.total_ml, 1)


@dataclass(frozen=True)
class Tables:
    days: dict[date, DayIntake]
    shifts: list[ShiftIntake]  # the newest note's word on each shift, oldest first
    shift_at: dict[datetime, str]  # shift start -> time of the note it is from


def tables(conn: sqlite3.Connection, key: str, tz: str, now: datetime) -> Tables:
    """Every table written by `now`; a newer note replaces what an older one said."""
    found = []
    for r in conn.execute(
        "SELECT doc_id, written_at, text FROM notes WHERE patient_key=? AND written_at IS NOT NULL"
        " AND text LIKE '%24 Hour Total%'", (key,)
    ):
        at = aware_utc(datetime.fromisoformat(r["written_at"]), NAIVE_NOTE_TIME)
        if at <= now and (t := read_table(r["text"], at, tz)) is not None:
            found.append((at, r["doc_id"], r["written_at"], t))
    days, shifts, shift_at = {}, {}, {}
    for _, doc_id, stored, t in sorted(found, key=lambda f: f[:2]):
        days |= {d: DayIntake(po, total, stored, doc_id) for d, (po, total) in t.days.items()}
        for s in t.shifts:
            shifts[s.start] = ShiftIntake(s.start, s.end, s.by_mouth_ml, s.total_ml, s.running, doc_id)
            shift_at[s.start] = stored
    return Tables(days, [shifts[k] for k in sorted(shifts)], shift_at)


SHIFT_MAX_AGE = timedelta(hours=36)


@dataclass(frozen=True)
class LatestShift:
    """The newest shift with a share by mouth: a nurse's percentage or a column of the table."""

    at: str
    doc_id: str
    percent: float | None = None  # as the nurse wrote it
    shift: ShiftIntake | None = None
    before: ShiftIntake | None = None  # the shift before one that is still running


def latest_shift(conn: sqlite3.Connection, key: str, tz: str, now: datetime) -> LatestShift | None:
    found = []
    for r in conn.execute(
        "SELECT o.at, o.doc_id, o.percent FROM oral_totals o JOIN visits v USING (patient_key, doc_id)"
        " WHERE patient_key=? AND o.period='shift' AND o.percent IS NOT NULL AND o.at IS NOT NULL"
        " AND v.role='nurse'", (key,)
    ):
        at = aware_utc(datetime.fromisoformat(r["at"]), NAIVE_NOTE_TIME)
        found.append((at, 1, LatestShift(r["at"], r["doc_id"], percent=r["percent"])))
    t = tables(conn, key, tz, now)
    if t.shifts:
        s = t.shifts[-1]
        before = next((x for x in t.shifts if x.end == s.start), None) if s.running else None
        found.append((s.end, 0, LatestShift(t.shift_at[s.start], s.doc_id, shift=s, before=before)))
    found = [f for f in found if now - SHIFT_MAX_AGE <= f[0] <= now]
    return max(found, key=lambda f: f[:2])[2] if found else None
