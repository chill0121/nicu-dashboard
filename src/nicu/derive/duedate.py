"""The upcoming date a note quote names ("eye exam in book for 12/28"), if any.

Accepted: "12/28", "12/28/30", "12/28/2030", "Dec 28", "August 25, 2031". Hyphenated numbers
are never dates here ("2-3x/week"). A date without a year is the closest one to the note's
day. Only dates from the note's own day on count, at most MAX_AHEAD (NO_YEAR_AHEAD without a
year) later. "week of" a date runs for seven days. With several upcoming dates the latest is
used, so an item is never hidden too early.
"""

import re
from dataclasses import dataclass
from datetime import date, timedelta

MAX_AHEAD = timedelta(days=730)
NO_YEAR_AHEAD = timedelta(days=120)

_MONTHS = {m: i for i, m in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
_WEEK = r"(?P<week>\bweek of\s+)?"
# A fraction of something ("1/2 strength", "1/4 L") is not a date.
_NOT_AMOUNT = r"(?!\s*(?:strength|volume|of|l|lpm|ml|oz|tsp|cups?)\b)"
_NUMERIC = re.compile(
    _WEEK + r"(?<![\d./-])(?P<month>\d{1,2})/(?P<day>\d{1,2})(?:/(?P<year>\d{4}|\d{2}))?(?![\d/-])"
    + _NOT_AMOUNT, re.IGNORECASE | re.ASCII)
_NAMED = re.compile(
    _WEEK + r"\b(?P<month>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+"
    r"(?P<day>\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(?P<year>\d{4})\b)?", re.IGNORECASE | re.ASCII)


@dataclass(frozen=True)
class DueDate:
    day: date
    last_day: date  # same as day, or six days later for "week of"


def _date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _resolve(month: int, day: int, year: str | None, note_day: date) -> date | None:
    if year is not None:
        found = _date(int(year) + (2000 if len(year) == 2 else 0), month, day)
        limit = MAX_AHEAD
    else:
        near = [d for y in (-1, 0, 1) if (d := _date(note_day.year + y, month, day))]
        found = min(near, key=lambda d: abs(d - note_day), default=None)
        limit = NO_YEAR_AHEAD
    return found if found is not None and found - note_day <= limit else None


def find_due(quote: str | None, note_day: date) -> DueDate | None:
    text = " ".join((quote or "").split())
    out = []
    for rx in (_NUMERIC, _NAMED):
        for m in rx.finditer(text):
            month = m["month"].lower()
            day = _resolve(_MONTHS.get(month) or int(month), int(m["day"]), m["year"], note_day)
            if day is None:
                continue
            last = day + timedelta(days=6) if m["week"] else day
            if last >= note_day:
                out.append(DueDate(day, last))
    return max(out, key=lambda d: (d.last_day, d.day), default=None)
