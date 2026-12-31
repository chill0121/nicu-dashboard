"""The doctors' intake table, read by code (invented data only)."""
from datetime import date, datetime
from zoneinfo import ZoneInfo

from nicu.derive.intaketable import read_table

TZ = "America/Los_Angeles"
TABLE = """I&O:
| | | | | | | |
Date | 03/04/31 0700 - 03/05/31 0659 | 03/05/31 0700 - 03/06/31 0659
Shift | 0700-1459 | 1500-2259 | 2300-0659 | 24 Hour Total | 0700-1459 | 1500-2259 | 2300-0659 | 24 Hour Total
INTAKE
P.O.(mL/kg) | 60(20) | 30(10) | 30(10) | 120(40) | 25(8.3) | | | 25(8.3)
NG/GT(mL/kg) | 60(20) | 90(30) | 90(30) | 240(80) | 75(25) | | | 75(25)
Shift Total(mL/kg) | 120(40) | 120(40) | 120(40) | 360(120) | 100(33.3) | | | 100(33.3)
OUTPUT
Shift Total(mL/kg) | 7(2) | | | 7(2) | | | |
"""


def when(d, h, m=0):
    return datetime(2031, 3, d, h, m, tzinfo=ZoneInfo(TZ))


def test_full_days_and_shifts():
    t = read_table(TABLE, when(5, 12, 40), TZ)
    assert t.days == {date(2031, 3, 4): (120, 360)}  # the 5th is not over
    assert [(s.by_mouth_ml, s.total_ml, s.running) for s in t.shifts] == [
        (60, 120, False), (30, 120, False), (30, 120, False), (25, 100, True)]
    assert t.shifts[-1].start == when(5, 7) and t.shifts[-1].end == when(5, 12, 40)
    assert t.shifts[2].start == when(4, 23) and t.shifts[2].end == when(5, 7)


def test_a_table_that_starts_mid_day_still_gives_that_days_total():
    text = """Date | 03/03/31 1500 - 03/04/31 0659 | 03/04/31 0700 - 03/05/31 0659
Shift | 1500-2259 | 2300-0659 | 24 Hour Total | 0700-1459 | 1500-2259 | 2300-0659 | 24 Hour Total
P.O. | 40 | 50 | 150 | 60 | 30 | | 90
Shift Total | 120 | 120 | 360 | 120 | 120 | | 240
"""
    t = read_table(text, when(4, 22), TZ)
    assert t.days == {date(2031, 3, 3): (150, 360)}
    assert t.shifts[-1].running and t.shifts[-1].start == when(4, 15)


def test_a_day_whose_night_is_blank_is_not_a_full_day():
    assert read_table(TABLE.replace("| 30(10) | 120(40) | 25", "| | 90(30) | 25")
                      .replace("| 120(40) | 360(120)", "| | 240(80)"), when(5, 12), TZ).days == {}


def test_impossible_or_misaligned_tables_are_refused():
    assert read_table(TABLE.replace("360(120)", "3600(1200)"), when(5, 12), TZ).days == {}
    assert read_table(TABLE.replace("120(40) | 25(8.3)", "500(160) | 25(8.3)"), when(5, 12), TZ).days == {}
    assert read_table(TABLE.replace("P.O.(mL/kg) | 60(20) |", "P.O.(mL/kg) |"), when(5, 12), TZ) is None
    assert read_table("no table here", when(5, 12), TZ) is None
