from datetime import date

import pytest

from nicu.derive.duedate import find_due

NOTE_DAY = date(2030, 12, 16)


@pytest.mark.parametrize(("quote", "first", "last"), [
    ("Eye exam booked for 12/28", date(2030, 12, 28), date(2030, 12, 28)),
    ("Lactation visit 12/28/30 at 1230 hr", date(2030, 12, 28), date(2030, 12, 28)),
    ("Clinic visit Wednesday, August 27, 2031 at 9 a.m.", date(2031, 8, 27), date(2031, 8, 27)),
    ("Repeat scan 1/5", date(2031, 1, 5), date(2031, 1, 5)),  # over the new year
    ("Eye screening in book for week of 12/28", date(2030, 12, 28), date(2031, 1, 3)),
    ("Visit 12/18 or 12/19", date(2030, 12, 19), date(2030, 12, 19)),  # stays until the later
    ("Hematocrit on gas 12/16", date(2030, 12, 16), date(2030, 12, 16)),  # the note's own day
])
def test_upcoming_date_is_found(quote, first, last):
    due = find_due(quote, NOTE_DAY)
    assert (due.day, due.last_day) == (first, last)


@pytest.mark.parametrize("quote", [
    None, "", "Consider repeat scan at term", "Scan on 12/3 was normal",
    "Reassess by 1/15/2030",  # explicit past year
    "Therapy 2-3x/week", "Evaluate at 34-35 weeks", "Exam 13/45", "Ratio 12/28/3000",
    "Give 1/2 strength feeds", "On 1/4 L of oxygen",
])
def test_no_upcoming_date(quote):
    assert find_due(quote, NOTE_DAY) is None
