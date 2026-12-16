"""Bradycardia tracker from extracted note facts (brady_events + visits).

Conservative by design: this is a clinical number. Anything unclear shows as "not stated"
(None), never as 0 and never as a guessed time.

Notes: a note is a `visits` row (one per ok-extracted note) with a time at or before `now`.
Only `visits` decides whether a day had notes; the `notes` table is never used, because a
note without extraction yields no facts. Naive `now` or naive note times raise ValueError.

Rows: a brady row with a NULL or negative count is ignored. A row whose period_text is
non-null is "counted" only if the period is clearly at most 24 hours (see
`period_is_short`); otherwise it is "excluded": it adds nothing to any count.

Counts:
- One note (counted rows only): the larger of the biggest single row count and the sum,
  over distinct stated event instants, of the max count at that instant. Rows restating
  events (no time, or the same instant) are never added up.
- A set of notes (one local day in the configured zone, or the last 24 hours, i.e. notes
  written in [now - 24 h, now]): the MAX over notes with counted rows, never the sum.
  Without counted rows: None if any excluded row exists; else 0 if a note from a role in
  CHARTING_ROLES exists (those roles chart bradycardia, so silence there means none);
  else None. Days without notes are None.
- A note's events count toward the local day of the note, even when the stated event
  time falls on the previous day.

Event times (time_text -> instant), see parse_clock for the accepted text:
1. The clock time is placed on the note's local date.
2. A local time that does not exist (spring-forward gap) or happens twice (fall-back hour)
   is ambiguous: no instant. No fallback to another day.
3. If that instant is at or before the note's time, it is the event time.
4. If it is after the note's time by at most AFTER_NOTE_SLACK, it is ambiguous (clock
   skew or yesterday?): no instant.
5. If it is later than that, it is the same clock time on the previous local day (again
   subject to rule 2).
6. An instant after `now` is treated as no instant.

Last event: a note's latest event is the max of its stated instants, and is unknown when
the note has events and any of these holds: no stated instant; a counted row with
non-null time_text that yields no instant (a different event at an unknown time); a
row with NULL time_text whose count exceeds the note's timed events (so it is not just a
restatement); an excluded row with events. The overall last event is the latest known
note-level time, unless a note with events at unknown times was written after it.
"""

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from nicu.derive.timeutil import today as local_today
from nicu.derive.visits import NAIVE_NOTE_TIME, NAIVE_NOW, aware_utc, note_instant

AFTER_NOTE_SLACK = timedelta(hours=2)
STRIP_DAYS = 7
WINDOW = timedelta(hours=24)

# Roles whose notes chart bradycardia: a note from them without brady rows means none.
CHARTING_ROLES = frozenset(
    {"physician_neonatology", "physician_other", "nurse", "respiratory_therapy"}
)

# period_text vocabulary for "clearly at most 24 hours" (all other periods are excluded).
SHORT_PERIOD_PHRASES = frozenset(
    {"overnight", "last night", "today", "this shift", "since midnight"}
)
MAX_PERIOD_HOURS = 24
_RE_PERIOD_HOURS = re.compile(
    r"(?:(?:over|in)\s+)?(?:(?:the\s+)?(?:past|last)\s+)?([0-9]{1,2})\s*(?:hours?|hrs?|h)"
)

_PREFIX = r"(?:(?:at|@)\s*)?"
_SUFFIX = r"\s*(?:hrs|hr|h)"
# 24-hour with colon: hour 00-09 with leading zero, or 13-23 (10-12 could be 12-hour).
_RE_24_COLON = re.compile(rf"{_PREFIX}(0[0-9]|1[3-9]|2[0-3]):([0-5][0-9])(?:{_SUFFIX})?")
# HHMM: leading zero, or any 00-23 hour with an hrs/h suffix ("2015" alone is year-like).
_RE_24_PLAIN_ZERO = re.compile(rf"{_PREFIX}(0[0-9])([0-5][0-9])(?:{_SUFFIX})?")
_RE_24_PLAIN_SUFFIX = re.compile(rf"{_PREFIX}([01][0-9]|2[0-3])([0-5][0-9]){_SUFFIX}")
_RE_12 = re.compile(rf"{_PREFIX}([0-9]{{1,2}})(?::([0-5][0-9]))?\s*([ap])\.?\s*m\.?")


@dataclass(frozen=True)
class BradyTracker:
    today_count: int | None
    last_24h_count: int | None
    last_event_at: datetime | None
    since_last_text: str | None
    strip_7d: list[tuple[date, int | None]]
    time_stated: bool
    latest_note_at: str | None


def parse_clock(text: str | None) -> tuple[int, int] | None:
    """(hour, minute) if the whole text is one unambiguous clock time, else None.

    Case-insensitive, ASCII digits only, optional leading "at"/"@". Accepted:
    - "HH:MM" without AM/PM only for hours 00-09 (leading zero) or 13-23, optional
      "h"/"hr"/"hrs" suffix. "10:30", "12:15" and "2:15" are rejected: a 12-hour writer
      could mean either half of the day.
    - "HHMM" with a leading zero ("0215"), or any 00-23 hour with an "h"/"hr"/"hrs"
      suffix ("2315 hrs"). "2015" alone is rejected (year-like).
    - 12-hour with AM/PM: "2:15 AM", "2 pm", "12:15 a.m." (= 00:15), hour 1-12.
    Everything else is rejected: vague text ("overnight"), approximations ("around 2 am"),
    ranges, lists of times and extra words.
    """
    if not text:
        return None
    s = text.strip().lower()
    for rx in (_RE_24_COLON, _RE_24_PLAIN_ZERO, _RE_24_PLAIN_SUFFIX):
        m = rx.fullmatch(s)
        if m:
            return int(m.group(1)), int(m.group(2))
    m = _RE_12.fullmatch(s)
    if m:
        h, mi = int(m.group(1)), int(m.group(2) or 0)
        if not 1 <= h <= 12:
            return None
        return h % 12 + (12 if m.group(3) == "p" else 0), mi
    return None


def period_is_short(text: str) -> bool:
    """True only if period_text clearly covers at most 24 hours."""
    s = " ".join(text.lower().split()).rstrip(".")
    if s in SHORT_PERIOD_PHRASES:
        return True
    m = _RE_PERIOD_HOURS.fullmatch(s)
    return bool(m) and 1 <= int(m.group(1)) <= MAX_PERIOD_HOURS


def since_text(delta: timedelta) -> str:
    """Floor to minutes under 1 h, hours under 48 h, else days."""
    minutes = int(delta.total_seconds() // 60)
    if minutes < 60:
        return f"{minutes} min"
    if minutes < 48 * 60:
        return f"{minutes // 60} h"
    return f"{minutes // (24 * 60)} d"


def _local_instant(day: date, hm: tuple[int, int], zone: ZoneInfo) -> datetime | None:
    """The instant of a local wall time, or None if it is skipped or repeated (DST)."""
    naive = datetime.combine(day, time(*hm))
    first = naive.replace(tzinfo=zone, fold=0)
    second = naive.replace(tzinfo=zone, fold=1)
    if first.utcoffset() != second.utcoffset():
        return None
    return first.astimezone(UTC)


def event_time(time_text: str | None, written: datetime, tz: str) -> datetime | None:
    """Event instant from time_text and the note's time (rules in the module docstring)."""
    written = aware_utc(written, NAIVE_NOTE_TIME)
    hm = parse_clock(time_text)
    if hm is None:
        return None
    zone = ZoneInfo(tz)
    day = written.astimezone(zone).date()
    cand = _local_instant(day, hm, zone)
    if cand is None:
        return None
    if cand <= written:
        return cand
    if cand - written <= AFTER_NOTE_SLACK:
        return None
    return _local_instant(day - timedelta(days=1), hm, zone)


@dataclass
class _Note:
    written: datetime
    raw_at: str
    role: str | None
    counted: bool = False  # has a counted row
    excluded: bool = False  # has an excluded row
    excluded_events: bool = False  # an excluded row reports events
    max_row: int = 0
    timed: dict[datetime, int] = field(default_factory=dict)
    restate_max: int = 0  # counted rows with NULL time_text
    unknown_time: bool = False  # counted row with events, stated time, no instant

    @property
    def count(self) -> int:
        return max(self.max_row, sum(self.timed.values()))

    def last_event(self) -> tuple[bool, datetime | None]:
        """(has events, latest event time if known)."""
        has_events = (self.counted and self.count > 0) or self.excluded_events
        if not has_events:
            return False, None
        if (
            not self.timed
            or self.unknown_time
            or self.excluded_events
            or self.restate_max > sum(self.timed.values())
        ):
            return True, None
        return True, max(self.timed)


def _aggregate(notes: list[_Note]) -> int | None:
    counted = [n.count for n in notes if n.counted]
    if counted:
        return max(counted)
    if any(n.excluded for n in notes):
        return None
    if any(n.role in CHARTING_ROLES for n in notes):
        return 0
    return None


def _load_notes(conn: sqlite3.Connection, key: str, now: datetime) -> dict[str, _Note]:
    notes: dict[str, _Note] = {}
    for doc_id, at, role in conn.execute(
        "SELECT doc_id, at, role FROM visits WHERE patient_key=? AND at IS NOT NULL", (key,)
    ):
        written = note_instant(at)
        if written <= now and (doc_id not in notes or written > notes[doc_id].written):
            notes[doc_id] = _Note(written, at, role)
    return notes


def _add_row(note: _Note, count: int, time_text, period_text, tz: str, now: datetime) -> None:
    if period_text is not None and not period_is_short(period_text):
        note.excluded = True
        note.excluded_events = note.excluded_events or count > 0
        return
    note.counted = True
    note.max_row = max(note.max_row, count)
    if count == 0:
        return
    if time_text is None:
        note.restate_max = max(note.restate_max, count)
        return
    at = event_time(time_text, note.written, tz)
    if at is None or at > now:
        note.unknown_time = True
    else:
        note.timed[at] = max(note.timed.get(at, 0), count)


def tracker(conn: sqlite3.Connection, key: str, tz: str, now: datetime) -> BradyTracker:
    now = aware_utc(now, NAIVE_NOW)
    notes = _load_notes(conn, key, now)
    for doc_id, count, time_text, period_text in conn.execute(
        "SELECT doc_id, count, time_text, period_text FROM brady_events WHERE patient_key=?",
        (key,),
    ):
        note = notes.get(doc_id)
        if note is not None and count is not None and count >= 0:
            _add_row(note, count, time_text, period_text, tz, now)

    zone = ZoneInfo(tz)
    by_day: dict[date, list[_Note]] = {}
    for n in notes.values():
        by_day.setdefault(n.written.astimezone(zone).date(), []).append(n)
    today = local_today(now, tz)
    days = [today - timedelta(days=STRIP_DAYS - 1 - i) for i in range(STRIP_DAYS)]
    strip = [(d, _aggregate(by_day.get(d, []))) for d in days]
    window = [n for n in notes.values() if n.written >= now - WINDOW]

    last: datetime | None = None
    unknown_after: list[datetime] = []
    for n in notes.values():
        has_events, at = n.last_event()
        if at is not None:
            last = at if last is None else max(last, at)
        elif has_events:
            unknown_after.append(n.written)
    if last is not None and any(w > last for w in unknown_after):
        last = None

    latest = max(notes.values(), key=lambda n: n.written, default=None)
    return BradyTracker(
        today_count=strip[-1][1],
        last_24h_count=_aggregate(window),
        last_event_at=last,
        since_last_text=since_text(now - last) if last is not None else None,
        strip_7d=strip,
        time_stated=last is not None,
        latest_note_at=latest.raw_at if latest else None,
    )
