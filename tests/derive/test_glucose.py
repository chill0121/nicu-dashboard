"""Blood sugar readings and the feeding changes marked beside them (invented data)."""

from datetime import UTC, datetime, timedelta

import pytest

from nicu.derive.glucose import feed_changes, readings
from nicu.store.db import connect

TZ, NOW = "America/Los_Angeles", datetime(2031, 3, 20, 20, 0, tzinfo=UTC)


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path)
    yield c
    c.close()


def lab(c, days, value, name="Glucose, POC", unit="mg/dL", flag="", key="twin_a"):
    c.execute("INSERT INTO labs (patient_key, resource_id, code, name, value, unit, flag, at, ref_low, ref_high)"
              " VALUES (?,?,?,?,?,?,?,?,70,99)",
              (key, f"r{days}{name}", name, name, value, unit, flag, (NOW - timedelta(days=days)).isoformat()))


def order(c, days, cal=None, minutes=None, route="tube", table="feeding_orders"):
    at = (NOW - timedelta(days=days)).isoformat()
    if table == "feeds":
        c.execute("INSERT INTO feeds (patient_key, doc_id, at, duration_min, route) VALUES ('twin_a',?,?,?,?)",
                  (f"f{days}", at, minutes, route))
    else:
        c.execute("INSERT INTO feeding_orders (patient_key, doc_id, at, cal_per_oz, duration_min, route)"
                  " VALUES ('twin_a',?,?,?,?,?)", (f"o{days}", at, cal, minutes, route))


def texts(c):
    return [x.text for x in feed_changes(c, "twin_a", TZ, NOW)]


def test_every_blood_glucose_test_counts_and_nothing_else(conn):
    lab(conn, 2, 64, flag="L")
    lab(conn, 1, 80, name="Glucose")
    lab(conn, 1.5, 5, name="Glucose, Urine")
    lab(conn, 1.4, 50, name="Glucose, CSF")
    lab(conn, 1.3, 4.4, name="Glucose, whole blood", unit="mmol/L")
    lab(conn, 1.2, None)
    lab(conn, -1, 90)
    lab(conn, 1, 70, key="twin_b")
    got = readings(conn, "twin_a", NOW)
    assert [(r.value, r.low) for r in got] == [(64, True), (80, False)]
    assert (got[0].ref_low, got[0].ref_high) == (70, 99)


def test_calorie_and_feed_length_changes_are_dated(conn):
    order(conn, 6, cal=24, minutes=60)
    order(conn, 4, cal=24, minutes=90)
    order(conn, 1, cal=22, minutes=90)
    got = feed_changes(conn, "twin_a", TZ, NOW)
    assert [(c.day.day, c.text) for c in got] == [
        (16, "Tube feeds lengthened from 60 to 90 minutes"), (19, "Calories lowered from 24 to 22 cal/oz")]


def test_one_days_copied_old_value_is_not_two_changes(conn):
    for days, cal in ((5, 22), (4, 22), (3, 24), (2, 22), (1, 22)):
        order(conn, days, cal=cal)
    assert texts(conn) == []


def test_two_changes_on_one_day_share_a_marker(conn):
    order(conn, 3, cal=22, minutes=60)
    order(conn, 2, cal=24, minutes=75)
    assert texts(conn) == ["Calories raised from 22 to 24 cal/oz; tube feeds lengthened from 60 to 75 minutes"]


def test_bottle_and_breast_times_are_not_tube_feed_lengths(conn):
    order(conn, 3, minutes=90)
    order(conn, 2, minutes=20, route="bottle", table="feeds")
    assert texts(conn) == []
    order(conn, 1, minutes=75, table="feeds")
    assert texts(conn) == ["Tube feeds shortened from 90 to 75 minutes"]


def test_therapists_copied_feeding_text_is_ignored(conn):
    order(conn, 3, cal=24)
    order(conn, 2, cal=22)
    order(conn, 1, cal=24)
    conn.execute("INSERT INTO visits VALUES ('twin_a','o1',?,'speech_therapy')", (NOW.isoformat(),))
    conn.execute("INSERT INTO visits VALUES ('twin_a','o2',?,'dietitian')", (NOW.isoformat(),))
    assert texts(conn) == ["Calories lowered from 24 to 22 cal/oz"]
