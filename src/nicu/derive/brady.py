"""Bradycardia tracker from extracted note facts (brady_events, brady_status, visits).

Conservative by design: this is a clinical number. Anything unclear shows as "not stated"
(None), never as 0 and never as a guessed time. The tracker is tagged SOURCE_NOTE.

Notes: a note is a `visits` row (one per ok-extracted note) with a time at or before `now`.
Only `visits` decides which notes exist; brady rows and statuses of other doc_ids are
ignored. Naive `now` or naive note times raise ValueError.

Rows (brady_events). A row is an EVENT row when its count is >= 1 (a stated count) or
when its count is NULL with count_stated false ("some, count not stated"). Other rows
(count 0, negative, or NULL without count_stated false) are ignored.
- Day attribution: a row with a parseable event_date_text (see parse_event_date) belongs
  to that local date; a row without event_date_text belongs to the note's local day. A
  row whose event_date_text is present but gives no usable date (unparseable, or more
  than 60 days old) is UNDATABLE: it is ignored entirely (no count, no blocking, no
  effect on the last event) and only counted in `undatable_rows`.
- Kind (facts-v4; NULL on older rows means current). A STANDING row ("continues to have
  occasional events") with no count, time, date or period is no event: it is skipped and
  never moves the last event, but it is not hidden either: it softens a 0 of its note's day
  to "none_partial", a day with nothing else reads "standing", and standing_since_last says
  a later day than the last event's holds one. In a NURSE note the same words report that
  shift (parents, 2026-12-22), so the row is an ordinary event with no stated count. A
  PAST row with no date, time or period is UNDATABLE. A count, time, date or period always
  wins over the standing label, so a mislabelled event still counts.
- Copy-forward (physician notes): an undated row from a PHYSICIAN_ROLES note whose
  normalized quote (quotenorm) equals that of an undated row from a physician note on an
  earlier local day belongs to the first day the quote was seen (as if dated that day;
  a clock time is placed on that day). Nurse and other notes are never suppressed.
- A row whose period_text is non-null and not clearly at most 24 hours (period_is_short)
  is EXCLUDED: it adds to no count; it blocks a 0 on the day it belongs to and hides the
  last event (below).

Counts per local day (and, the same way, for the last 24 hours):
- Counted rows of one note on one day form a bucket. The bucket count is the larger of
  its biggest single stated count and the sum, over distinct stated event instants, of
  the max count at that instant (restatements never add up).
- The day is "count" (the MAX over buckets, because copy-forward text repeats in later notes;
  the one exception is the largest counts of separate nursing shifts, see _shift_sum) when any stated count belongs to it; else
  "some_count_not_stated" (None) when an event row without a count belongs to it; else
  "not_stated" (None) when an excluded event row blocks it; else
  "none_reported" (0) when a note written that day has brady_status none_reported with a
  non-empty quote (the guard verified it) that covers the whole day; else "none_partial"
  (None) when the only none statements name a shift or time of day (see none_scope), else
  "not_stated" (None). A dated row from an
  old note therefore never raises today's count.
- The last 24 hours use rows of the notes written in [now - 24 h, now]: a row with a
  known event instant counts only if that instant is in the window; a date-only row
  (dated, no instant; this includes physician copy-forward rows) only if its date is
  today's local date; other undated rows by their note's time.

Event times (time_text -> instant), see parse_clock for the accepted text. Undated rows:
1. The clock time is placed on the note's local date.
2. A local time that does not exist (spring-forward gap) or happens twice (fall-back hour)
   is ambiguous: no instant. No fallback to another day.
3. If that instant is at or before the note's time, it is the event time.
4. If it is after the note's time by at most AFTER_NOTE_SLACK, it is ambiguous (clock
   skew or yesterday?): no instant.
5. If it is later than that, it is the same clock time on the previous local day (again
   subject to rule 2).
6. An instant after `now` is treated as no instant.
Dated rows place the clock time on the stated date; an instant after the note's time,
after `now`, or in a DST gap/fold has no instant.

Last event (last_event_at, shown as an hours text): the latest known instant, hidden
(None) when an event row without a known instant might be later:
- an undated row (no time, unusable time, or excluded) in a note written at or
  after that instant, unless it is a plain restatement (a stated count, no time_text, at
  most the note's own timed events, in the note that holds those instants);
- a dated row without a known instant on a later date, or on the same date unless its
  stated count is at most the timed events known on that date;
- a dated excluded row on that date or later.
Help: a row whose stimulation is tactile or other needed help. helped_7d and last_helped_day use
the day the row belongs to. uncounted_7d holds the days with an event row that has no count, so a
count on such a day is a minimum.
last_event_date: the latest date any counted event row belongs to (never later than
today, since dates are never after their note), or None when an excluded event row is in
a note of a later day.
since_last_text: the hours text when last_event_at is known; else "last recorded today",
"last recorded yesterday" or "last recorded N days ago" from last_event_date.
"""

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from nicu.derive.quotenorm import normalize_quote
from nicu.derive.timeutil import today as local_today
from nicu.derive.visits import NAIVE_NOTE_TIME, NAIVE_NOW, aware_utc, note_instant

AFTER_NOTE_SLACK = timedelta(hours=2)
STRIP_DAYS = 7
WINDOW = timedelta(hours=24)

SOURCE_NOTE = "from notes"
MAX_EVENT_DATE_AGE_DAYS = 60
NONE_REPORTED = "none_reported"
# Copy-forward suppression (fix round I6) applies to rows from these roles only.
PHYSICIAN_ROLES = frozenset({"physician_neonatology", "physician_other"})

HELP = frozenset({"tactile", "other"})  # stimulation values that mean the event needed help
SHIFT_ROLE = "nurse"  # nurse notes describe one shift: "occasional events" happened in it

# Day flags (day_flags_7d values).
FLAG_COUNT = "count"
FLAG_SOME = "some_count_not_stated"
FLAG_NONE = "none_reported"
FLAG_NONE_PARTIAL = "none_partial"  # none reported for one shift / part of the day only
FLAG_NOT_STATED = "not_stated"
FLAG_STANDING = "standing"  # only a general "occasional events" remark that day
DAY_FLAGS = (FLAG_COUNT, FLAG_SOME, FLAG_NONE, FLAG_NONE_PARTIAL, FLAG_STANDING, FLAG_NOT_STATED)
TEXT_SOME = "events noted, count not stated"
TEXT_NONE = "none reported"
TEXT_NONE_PARTIAL = "none reported for part of the day"
TEXT_STANDING = "occasional events mentioned"
TEXT_NOT_STATED = "not stated"

# period_text vocabulary for "clearly at most 24 hours" (all other periods are excluded).
SHORT_PERIOD_PHRASES = frozenset(
    {"overnight", "last night", "today", "this shift", "since midnight", "during shift", "during the shift",
     "during this shift", "this morning", "this afternoon", "this evening", "tonight"}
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


_MONTHS = {
    m: i + 1
    for i, names in enumerate(
        ("jan january", "feb february", "mar march", "apr april", "may", "jun june",
         "jul july", "aug august", "sep sept september", "oct october", "nov november",
         "dec december")
    )
    for m in names.split()
}  # fmt: skip
# Dates are searched anywhere in the text ("12/13 at 0300", "Monday 12/14", "12.13").
_RE_DATE_NUM = re.compile(
    r"(?<![0-9/.\-])([0-9]{1,2})([/.\-])(?::(?=[0-9]))?([0-9]{1,2})(?:\2([0-9]{4}|[0-9]{2}))?(?![0-9])",
    re.ASCII,
)
_RE_DATE_NAME = re.compile(
    r"\b([a-z]+)\.?\s+([0-9]{1,2})(?:st|nd|rd|th)?\b(?:,?\s+([0-9]{4})\b)?", re.ASCII
)


@dataclass(frozen=True)
class BradyTracker:
    today_count: int | None
    last_24h_count: int | None
    last_event_at: datetime | None
    since_last_text: str | None
    strip_7d: list[tuple[date, int | None]]
    time_stated: bool
    latest_note_at: str | None
    day_flags_7d: dict[date, str] = field(default_factory=dict)
    today_text: str = TEXT_NOT_STATED
    last_24h_text: str = TEXT_NOT_STATED
    last_event_date: date | None = None
    source: str = SOURCE_NOTE
    standing_since_last: bool = False  # a day after last_event_date mentions occasional events
    helped_7d: set[date] = field(default_factory=set)  # days with an event that needed help
    uncounted_7d: set[date] = field(default_factory=set)  # days with events that have no count
    last_helped_day: date | None = None
    unclear_7d: set[date] = field(default_factory=set)  # days with events over an unclear or long period
    today_overnight: bool = False  # today's count comes only from night-shift nurse notes
    undatable_rows: int = 0  # event rows whose event_date_text gave no usable date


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


def _resolve(month: int, day: int, year: str | None, note_day: date) -> date | None:
    if year is not None:
        years = [int(year) + (2000 if len(year) == 2 else 0)]
    else:
        years = [note_day.year, note_day.year - 1]
    for y in years:
        try:
            cand = date(y, month, day)
        except ValueError:
            continue
        if cand <= note_day:
            if (note_day - cand).days > MAX_EVENT_DATE_AGE_DAYS:
                return None
            return cand
    return None


def parse_event_date(text: str | None, note_day: date) -> date | None:
    """The local date an event_date_text names, relative to the note's local date.

    The date is searched anywhere in the text (case-insensitive, ASCII digits): "MM/DD",
    "MM-DD" or "MM.DD", optionally with a 2- or 4-digit year, and "Dec 13" / "December
    13th" / "Dec. 13, 2026". Without a year the note's year is used, or the previous year
    when the date would fall after the note's date. None when the text names no date or
    two different dates, or the date is not real, after the note's date (explicit
    year) or more than MAX_EVENT_DATE_AGE_DAYS before it.
    """
    if not text:
        return None
    s = " ".join(text.lower().split())
    found: set[date | None] = set()
    for m in _RE_DATE_NUM.finditer(s):
        found.add(_resolve(int(m.group(1)), int(m.group(3)), m.group(4), note_day))
    for m in _RE_DATE_NAME.finditer(s):
        if m.group(1) in _MONTHS:
            found.add(_resolve(_MONTHS[m.group(1)], int(m.group(2)), m.group(3), note_day))
    if len(found) != 1:
        return None
    return found.pop()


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


def _dated_time(time_text, day: date, written: datetime, tz: str) -> datetime | None:
    """A clock time placed on a stated date: no instant if after the note or DST-ambiguous."""
    hm = parse_clock(time_text)
    if hm is None:
        return None
    cand = _local_instant(day, hm, ZoneInfo(tz))
    return cand if cand is not None and cand <= written else None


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


# A none statement that names a shift or time of day covers only part of the day.
_RE_DAY_SHIFT = re.compile(r"\bday\s+shift\b|\bdays\b", re.IGNORECASE)
_RE_NIGHT_SHIFT = re.compile(r"\bnight\s+shift\b|\bnights\b", re.IGNORECASE)
_RE_OTHER_SCOPE = re.compile(
    r"\bthis\s+shift\b|\bam\b|\bpm\b|\bmorning\b|\bafternoon\b|\bevening\b", re.IGNORECASE
)


def none_scope(quote: str) -> tuple[bool, bool, bool]:
    """(partial, names a day-shift word, names a night-shift word) for a none quote.

    Partial: the quote holds a shift or time-of-day word (day shift, night shift, days,
    nights, this shift, AM, PM, morning, afternoon, evening; word-bounded, any case).
    "overnight", "today", "24 hours" and "past 24" do not make it partial."""
    day = bool(_RE_DAY_SHIFT.search(quote))
    night = bool(_RE_NIGHT_SHIFT.search(quote))
    return day or night or bool(_RE_OTHER_SCOPE.search(quote)), day, night


_RE_OWN_SHIFT = re.compile(r"(?:during\s+|over\s+)?(?:this\s+|the\s+|my\s+)?shift", re.IGNORECASE)


@dataclass
class _Note:
    written: datetime
    raw_at: str
    day: date
    shift: tuple[date, str] | None = None  # nurse notes, unless written near shift change
    role: str | None = None
    none_reported: bool = False  # a none statement for the whole day
    standing: bool = False  # holds a standing phrase ("occasional events"): no plain 0 that day
    none_scopes: tuple[bool, bool] | None = None  # partial none: (day shift, night shift)


@dataclass
class _Row:
    note: _Note
    count: int | None  # None: some events, count not stated
    day: date  # attributed local date
    dated: bool  # belongs to a stated date (parsed, or a physician copy-forward)
    excluded: bool  # period not clearly at most 24 hours
    time_text: str | None
    at: datetime | None  # known event instant
    quote: str = ""  # normalized
    info: tuple = ()  # (doc_id, count_stated, event_date_text, period_text, raw quote): trace only
    helped: bool = False
    moved: bool = False  # copy-forward moved it to the first day its quote was seen

    @property
    def has_time(self) -> bool:
        return self.time_text is not None


@dataclass
class _Bucket:
    max_row: int = 0
    timed: dict[datetime, int] = field(default_factory=dict)

    @property
    def count(self) -> int:
        return max(self.max_row, sum(self.timed.values()))


def _shift(local: datetime) -> tuple[date, str] | None:
    """The 12-hour nursing shift (start date, name) a note was written in; None from 7 to 9,
    when it can come from either the ending or the starting one."""
    if local.hour in (7, 8, 19, 20):
        return None
    if 9 <= local.hour < 19:
        return local.date(), "day"
    return local.date() - timedelta(days=1 if local.hour < 7 else 0), "night"


def _load_notes(conn: sqlite3.Connection, key: str, now: datetime, zone: ZoneInfo) -> dict[str, _Note]:
    notes: dict[str, _Note] = {}
    for doc_id, at, role in conn.execute(
        "SELECT doc_id, at, role FROM visits WHERE patient_key=? AND at IS NOT NULL", (key,)
    ):
        written = note_instant(at)
        if written <= now and (doc_id not in notes or written > notes[doc_id].written):
            local = written.astimezone(zone)
            notes[doc_id] = _Note(written, at, local.date(), role=role,
                                  shift=_shift(local) if role == SHIFT_ROLE else None)
    for doc_id, status, quote in conn.execute(
        "SELECT doc_id, status, quote FROM brady_status WHERE patient_key=?", (key,)
    ):
        n = notes.get(doc_id)
        if n is not None and status == NONE_REPORTED and isinstance(quote, str) and quote.strip():
            partial, day_shift, night_shift = none_scope(quote)
            if not partial:
                n.none_reported = True
            else:
                d, nt = n.none_scopes or (False, False)
                n.none_scopes = (d or day_shift, nt or night_shift)
    return notes


def _instant_for(r: "_Row", tz: str, now: datetime) -> datetime | None:
    if r.excluded or r.time_text is None:
        return None
    at = (_dated_time(r.time_text, r.day, r.note.written, tz) if r.dated
          else event_time(r.time_text, r.note.written, tz))  # fmt: skip
    return at if at is not None and at <= now else None


def _load_rows(conn, key, notes: dict[str, _Note], tz: str, now: datetime) -> tuple[list[_Row], int]:
    rows, skipped = _scan_rows(conn, key, notes, tz, now)
    return rows, sum(1 for _, _, why in skipped if why == "undatable")


def _scan_rows(conn, key, notes: dict[str, _Note], tz: str, now: datetime):
    """(event rows, skipped): skipped holds (note, row values,
    "undatable" | "no_count" | "standing")."""
    rows, skipped = [], []
    for doc_id, count, stated, time_text, date_text, period_text, quote, kind, stim in conn.execute(
        "SELECT doc_id, count, count_stated, time_text, event_date_text, period_text, quote, kind,"
        " stimulation"
        " FROM brady_events WHERE patient_key=?",
        (key,),
    ):
        note = notes.get(doc_id)
        if note is None:
            continue
        vals = (doc_id, count, stated, time_text, date_text, period_text, quote)
        if count is None:
            if stated is None or stated:
                skipped.append((note, vals, "no_count"))
                continue
        elif count < 1:
            skipped.append((note, vals, "no_count"))
            continue
        if time_text is None and date_text is None and period_text is None:
            if kind == "standing" and count is None and note.role != SHIFT_ROLE:
                note.standing = True
                skipped.append((note, vals, "standing"))
                continue
            if kind == "past":
                skipped.append((note, vals, "undatable"))
                continue
        dated = date_text is not None
        day = parse_event_date(date_text, note.day) if dated else note.day
        if day is None:
            skipped.append((note, vals, "undatable"))
            continue
        excluded = period_text is not None and not period_is_short(period_text)
        r = _Row(note, count, day, dated, excluded, time_text, None, normalize_quote(quote),
                 (doc_id, stated, date_text, period_text, quote), stim in HELP)
        rows.append(r)
    rows = _merge_fragments(rows)
    _copy_forward(rows)
    for r in rows:
        r.at = _instant_for(r, tz, now)
    return rows, skipped


def _merge_fragments(rows: list[_Row]) -> list[_Row]:
    """An uncounted row whose words are part of a counted row's sentence in the same note is that
    same event read twice: drop it, keeping only that help was needed."""
    kept = []
    for r in rows:
        whole = next((w for w in rows if w is not r and w.note is r.note and w.day == r.day and w.count is not None
                      and r.count is None and r.quote and r.quote in w.quote), None)
        if whole is None:
            kept.append(r)
        else:
            whole.helped = whole.helped or r.helped
    return kept


def _copy_forward(rows: list[_Row]) -> None:
    """Undated physician rows repeating an earlier day's physician quote: first day wins."""
    first: dict[str, date] = {}
    md = [r for r in rows if not r.dated and r.quote and r.note.role in PHYSICIAN_ROLES]
    for r in md:
        if r.quote not in first or r.note.day < first[r.quote]:
            first[r.quote] = r.note.day
    for r in md:
        if r.note.day > first[r.quote]:
            r.day, r.dated, r.moved = first[r.quote], True, True


def _counted(r: _Row) -> bool:
    return not r.excluded


def _own_shift(period_text: str | None) -> bool:
    return period_text is None or bool(_RE_OWN_SHIFT.fullmatch(period_text.strip()))


def _overnight(rows: list[_Row]) -> bool:
    counted = [r for r in rows if _counted(r)]
    return bool(counted) and all(
        r.note.shift is not None and r.note.shift[1] == "night" and not r.dated and not r.has_time
        for r in counted)


def _shift_sum(rows: list[_Row]) -> int:
    """The largest count of each nursing shift, added up: separate shifts report separate events.

    Only plain statements about the shift itself count (no time, date or period, which could
    point at another shift), and the same words in a second shift are taken as copied."""
    best: dict[tuple[date, str], int] = {}
    seen: dict[str, tuple[date, str]] = {}
    for r in sorted(rows, key=lambda r: r.note.written):
        shift = r.note.shift
        if shift is None or r.count is None or r.dated or r.has_time or not _own_shift(r.info[3]):
            continue
        if seen.setdefault(r.quote, shift) != shift:
            continue
        best[shift] = max(best.get(shift, 0), r.count)
    return sum(best.values())


def _flag(rows: list[_Row], notes: list[_Note]) -> tuple[str, int | None]:
    """Day flag and count for rows belonging to one period and the notes written in it."""
    buckets: dict[int, _Bucket] = {}
    some = blocked = False
    for r in rows:
        if not _counted(r):
            blocked = True
            continue
        if r.count is None:
            some = True
            continue
        b = buckets.setdefault(id(r.note), _Bucket())
        b.max_row = max(b.max_row, r.count)
        if r.at is not None:
            b.timed[r.at] = max(b.timed.get(r.at, 0), r.count)
    if buckets:
        return FLAG_COUNT, max(_shift_sum(rows), *(b.count for b in buckets.values()))
    if some:
        return FLAG_SOME, None
    if not blocked and any(n.none_reported for n in notes):
        return (FLAG_NONE_PARTIAL, None) if any(n.standing for n in notes) else (FLAG_NONE, 0)
    partials = [n.none_scopes for n in notes if n.none_scopes is not None]
    if not blocked and partials:
        both = any(d for d, _ in partials) and any(nt for _, nt in partials)
        both = both and not any(n.standing for n in notes)
        return (FLAG_NONE, 0) if both else (FLAG_NONE_PARTIAL, None)
    return (FLAG_STANDING if any(n.standing for n in notes) else FLAG_NOT_STATED), None


def _text(flag: str, count: int | None) -> str:
    if flag == FLAG_COUNT:
        return f"{count} event" + ("" if count == 1 else "s")
    return {FLAG_SOME: TEXT_SOME, FLAG_NONE: TEXT_NONE,
            FLAG_NONE_PARTIAL: TEXT_NONE_PARTIAL, FLAG_STANDING: TEXT_STANDING}.get(flag, TEXT_NOT_STATED)


def _last_event_at(rows: list[_Row], zone: ZoneInfo) -> datetime | None:
    timed = [r for r in rows if r.at is not None]
    if not timed:
        return None
    last = max(r.at for r in timed)
    last_day = last.astimezone(zone).date()
    note_timed: dict[int, dict[datetime, int]] = {}
    day_timed: dict[date, dict[datetime, int]] = {}
    for r in timed:
        for d, k in ((note_timed, id(r.note)), (day_timed, r.at.astimezone(zone).date())):
            slot = d.setdefault(k, {})
            slot[r.at] = max(slot.get(r.at, 0), r.count or 0)
    for r in rows:
        if r.at is not None:
            continue
        if r.dated:
            if r.day > last_day:
                return None
            if r.day == last_day and (
                r.excluded or r.count is None or r.has_time
                or r.count > sum(day_timed.get(r.day, {}).values())
            ):
                return None
            continue
        if r.note.written < last:
            continue
        mine = note_timed.get(id(r.note))
        restatement = (
            mine is not None and not r.excluded and r.day is not None and not r.has_time
            and r.count is not None and r.count <= sum(mine.values())
        )  # fmt: skip
        if not restatement:
            return None
    return last


def _last_event_date(rows: list[_Row]) -> date | None:
    known = [r.day for r in rows if _counted(r)]
    if not known:
        return None
    last = max(known)
    if any(not _counted(r) and r.note.day > last for r in rows):
        return None
    return last


def _since(now: datetime, last_at: datetime | None, last_day: date | None, today: date):
    if last_at is not None:
        return since_text(now - last_at)
    if last_day is None:
        return None
    n = (today - last_day).days
    if n == 0:
        return "last recorded today"
    if n == 1:
        return "last recorded yesterday"
    return f"last recorded {n} days ago"


def tracker(conn: sqlite3.Connection, key: str, tz: str, now: datetime) -> BradyTracker:
    now = aware_utc(now, NAIVE_NOW)
    zone = ZoneInfo(tz)
    notes = _load_notes(conn, key, now, zone)
    rows, undatable = _load_rows(conn, key, notes, tz, now)
    today = local_today(now, tz)

    days = [today - timedelta(days=STRIP_DAYS - 1 - i) for i in range(STRIP_DAYS)]
    rows_by_day: dict[date, list[_Row]] = {}
    for r in rows:
        rows_by_day.setdefault(r.day, []).append(r)
    notes_by_day: dict[date, list[_Note]] = {}
    for n in notes.values():
        notes_by_day.setdefault(n.day, []).append(n)
    flags = {d: _flag(rows_by_day.get(d, []), notes_by_day.get(d, [])) for d in days}

    start = now - WINDOW
    w_notes = [n for n in notes.values() if n.written >= start]
    w_ids = {id(n) for n in w_notes}

    def in_window(r: _Row) -> bool:
        if id(r.note) not in w_ids:
            return False
        if r.at is not None:
            return r.at >= start
        return r.day == today if r.dated else True

    w_rows = [r for r in rows if in_window(r)]
    w_flag, w_count = _flag(w_rows, w_notes)

    last_at = _last_event_at(rows, zone)
    last_day = _last_event_date(rows)
    t_flag, t_count = flags[today]
    latest = max(notes.values(), key=lambda n: n.written, default=None)
    return BradyTracker(
        today_count=t_count,
        last_24h_count=w_count,
        last_event_at=last_at,
        since_last_text=_since(now, last_at, last_day, today),
        strip_7d=[(d, flags[d][1]) for d in days],
        time_stated=last_at is not None,
        latest_note_at=latest.raw_at if latest else None,
        day_flags_7d={d: flags[d][0] for d in days},
        today_text=_text(t_flag, t_count),
        last_24h_text=_text(w_flag, w_count),
        last_event_date=last_day,
        standing_since_last=any(n.standing and (last_day is None or n.day > last_day)
                                for n in notes.values()),
        helped_7d={r.day for r in rows if r.helped and _counted(r) and r.day in flags},
        uncounted_7d={r.day for r in rows if r.count is None and _counted(r) and r.day in flags},
        last_helped_day=max((r.day for r in rows if r.helped and _counted(r)), default=None),
        unclear_7d={r.day for r in rows if not _counted(r) and r.day in flags},
        today_overnight=t_flag == FLAG_COUNT and _overnight(rows_by_day.get(today, [])),
        undatable_rows=undatable,
    )


@dataclass(frozen=True)
class TracedRow:
    """One brady row as the tracker treats it (trace command only; holds the raw quote)."""

    doc_id: str
    note_day: date
    count: int | None
    count_stated: int | None
    event_date_text: str | None
    period_text: str | None
    time_text: str | None
    quote: str
    treatment: str  # counted | copy-forward | undatable | attributed | no_count | standing
    day: date | None  # the local date the row belongs to (None: undatable / no count)
    excluded: bool  # period longer than 24 h: counts for nothing


@dataclass(frozen=True)
class TracedNote:
    doc_id: str
    written: datetime
    day: date
    role: str | None
    none_reported: bool
    none_scopes: tuple[bool, bool] | None


def trace(conn: sqlite3.Connection, key: str, tz: str, now: datetime):
    """(notes, rows, flags): every visit note, every brady row with its treatment, and the
    day flag function inputs. Same loading code as `tracker`."""
    now = aware_utc(now, NAIVE_NOW)
    zone = ZoneInfo(tz)
    notes = _load_notes(conn, key, now, zone)
    rows, skipped = _scan_rows(conn, key, notes, tz, now)
    out: list[TracedRow] = []
    for r in rows:
        doc_id, stated, date_text, period_text, quote = r.info
        if r.moved:
            how = "copy-forward"
        elif r.day != r.note.day:
            how = "attributed"
        else:
            how = "counted"
        out.append(TracedRow(doc_id, r.note.day, r.count, stated, date_text, period_text,
                             r.time_text, quote, how, r.day, r.excluded))
    for note, (doc_id, count, stated, time_text, date_text, period_text, quote), why in skipped:
        out.append(TracedRow(doc_id, note.day, count, stated, date_text, period_text,
                             time_text, quote, why, None, False))
    traced_notes = {
        d: TracedNote(d, n.written, n.day, n.role, n.none_reported, n.none_scopes)
        for d, n in notes.items()
    }
    return traced_notes, out, (notes, rows)


def day_helped(inner, day: date) -> bool:
    """True when an event of that day needed help, from trace()'s third value."""
    return any(r.day == day and r.helped and _counted(r) for r in inner[1])


def day_flag(inner, day: date) -> tuple[str, int | None]:
    """The tracker's flag and count for one local day, from trace()'s third value."""
    notes, rows = inner
    return _flag([r for r in rows if r.day == day], [n for n in notes.values() if n.day == day])
