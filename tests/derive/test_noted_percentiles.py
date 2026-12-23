"""The percentiles a dietitian writes in a note (invented text)."""

from datetime import UTC, date, datetime, timedelta

import pytest

from nicu.derive.growthnote import noted_history
from nicu.store.db import connect

NOW = datetime(2031, 1, 5, 20, 0, tzinfo=UTC)
TEXT = ("Sunday Measurements Date: 1/2 Growth Chart: Fenton 2013 Weight: 1900 g Weight/Age %tile: 41 %ile "
        "(z score: -0.23) Length: 42 cm Length/Age %tile: 55 %ile HC: 30 cm HC/Age %tile: 38 %ile Goal: 15 g/kg/day")



def noted_percentiles(c, key, now):
    return next(reversed(noted_history(c, key, now)), None)


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path)
    yield c
    c.close()


def note(c, id, days, text, role="dietitian"):
    at = (NOW - timedelta(days=days)).isoformat()
    c.execute("INSERT INTO notes (patient_key, doc_id, written_at, type_label, text) VALUES ('twin_a',?,?,'N',?)",
              (id, at, text))
    c.execute("INSERT INTO visits VALUES ('twin_a',?,?,?)", (id, at, role))


def test_reads_the_newest_dietitian_note(conn):
    note(conn, "old", 9, TEXT.replace("41 %ile", "30 %ile"))
    note(conn, "new", 1, TEXT)
    note(conn, "rn", 0, TEXT.replace("41 %ile", "99 %ile"), role="nurse")
    got = noted_percentiles(conn, "twin_a", NOW)
    assert (got.weight, got.length, got.head) == (41, 55, 38)
    assert got.chart == "Fenton 2013" and got.measured == date(2031, 1, 2)


def test_a_measurement_date_from_last_year(conn):
    note(conn, "n", 1, TEXT.replace("Date: 1/2 ", "Date: 12/30 "))
    assert noted_percentiles(conn, "twin_a", NOW).measured == date(2030, 12, 30)


def test_missing_parts_stay_missing(conn):
    assert noted_percentiles(conn, "twin_a", NOW) is None
    note(conn, "n", 1, "Growth Chart: Fenton Weight/Age %tile: 7 %ile")
    got = noted_percentiles(conn, "twin_a", NOW)
    assert (got.weight, got.length, got.head, got.measured) == (7, None, None, None)


def test_a_note_without_a_named_chart_is_not_used(conn):
    note(conn, "n", 1, "Weight/Age %tile: 7 %ile")
    assert noted_percentiles(conn, "twin_a", NOW) is None


def test_line_breaks_inside_the_template(conn):
    note(conn, "n", 1, TEXT.replace("Measurements Date:", "Measurements\nDate:").replace("Growth Chart", "Growth\nChart"))
    got = noted_percentiles(conn, "twin_a", NOW)
    assert got.measured == date(2031, 1, 2) and got.weight == 41


def test_history_has_one_entry_per_measurement_day(conn):
    note(conn, "a", 9, TEXT.replace("1/2 ", "12/26 ").replace("41 %ile", "30 %ile"))
    note(conn, "b", 2, TEXT.replace("41 %ile", "40 %ile"))
    note(conn, "c", 1, TEXT)  # the same measurements, corrected
    assert [p.weight for p in noted_history(conn, "twin_a", NOW)] == [30, 41]


def test_above_99_stays_above_99(conn):
    note(conn, "n", 1, TEXT.replace("41 %ile", ">99 %ile"))
    assert noted_percentiles(conn, "twin_a", NOW).weight > 99
