from datetime import date

import pytest

from nicu.derive.growth import growth
from nicu.store.db import connect

LA = "America/Los_Angeles"


@pytest.fixture
def conn(tmp_path):
    return connect(tmp_path / "data")


def add(conn, kind, value, at, source="api", key="a"):
    conn.execute(
        "INSERT INTO measurements (patient_key, kind, value, unit, at, source) VALUES (?,?,?,?,?,?)",
        (key, kind, value, "g", at, source),
    )


def test_empty(conn):
    g = growth(conn, "a", LA, date(2026, 1, 20))
    assert g.latest is None and g.change_g is None and g.trend_7d == []
    assert g.length is None and g.head is None


def test_single_point_has_no_change(conn):
    add(conn, "weight_g", 1500, "2026-01-19T18:00:00Z")
    g = growth(conn, "a", LA, date(2026, 1, 20))
    assert g.latest.value == 1500 and g.latest.source == "api"
    assert g.change_g is None


def test_latest_per_day_and_change(conn):
    add(conn, "weight_g", 1490, "2026-01-18T18:00:00Z")
    add(conn, "weight_g", 1500, "2026-01-19T08:00:00Z")
    add(conn, "weight_g", 1510, "2026-01-19T20:00:00Z")  # latest on Jan 19 (local)
    g = growth(conn, "a", LA, date(2026, 1, 20))
    assert g.latest.value == 1510
    assert g.change_g == 20
    assert [p.value for p in g.trend_7d] == [1490, 1510]


def test_api_wins_over_note_same_day_even_if_note_later(conn):
    add(conn, "weight_g", 1500, "2026-01-19T10:00:00Z", "api")
    add(conn, "weight_g", 1550, "2026-01-19T20:00:00Z", "note")
    g = growth(conn, "a", LA, date(2026, 1, 20))
    assert (g.latest.value, g.latest.source) == (1500, "api")


def test_note_used_when_no_api_that_day(conn):
    add(conn, "weight_g", 1500, "2026-01-18T10:00:00Z", "api")
    add(conn, "weight_g", 1530, "2026-01-19T10:00:00Z", "note")
    g = growth(conn, "a", LA, date(2026, 1, 20))
    assert (g.latest.value, g.latest.source) == (1530, "note")
    assert g.change_g == 30


def test_utc_after_midnight_belongs_to_previous_local_day(conn):
    add(conn, "weight_g", 1500, "2026-01-19T10:00:00Z")
    add(conn, "weight_g", 1520, "2026-01-20T02:00:00Z")  # Jan 19 18:00 local, same day
    g = growth(conn, "a", LA, date(2026, 1, 20))
    assert len(g.trend_7d) == 1 and g.latest.value == 1520
    assert g.change_g is None


def test_trend_capped_at_seven_ordered(conn):
    for d in range(1, 11):
        add(conn, "weight_g", 1000 + d, f"2026-01-{d:02d}T18:00:00Z")
    g = growth(conn, "a", LA, date(2026, 1, 10))
    assert [p.value for p in g.trend_7d] == [1004, 1005, 1006, 1007, 1008, 1009, 1010]


def test_future_points_ignored(conn):
    add(conn, "weight_g", 1500, "2026-01-19T18:00:00Z")
    add(conn, "weight_g", 1600, "2026-01-25T18:00:00Z")
    assert growth(conn, "a", LA, date(2026, 1, 20)).latest.value == 1500


@pytest.mark.parametrize(
    "ats",
    [
        # spring forward 2026-03-08: 23h day; late evening Mar 8 local is Mar 9 UTC
        ("2026-03-07T20:00:00Z", "2026-03-08T09:00:00Z", "2026-03-09T07:30:00Z"),
        # fall back 2026-11-01: 25h day
        ("2026-10-31T20:00:00Z", "2026-11-01T07:30:00Z", "2026-11-02T08:30:00Z"),
    ],
)
def test_dst_days_group_correctly(conn, ats):
    # 3 points on 3 consecutive local days around DST
    for i, at in enumerate(ats):
        add(conn, "weight_g", 1000 + i, at)
    day = date(2026, 3, 9) if ats[0].startswith("2026-03") else date(2026, 11, 2)
    g = growth(conn, "a", LA, day)
    assert [p.value for p in g.trend_7d] == [1000, 1001, 1002]
    assert g.change_g == 1


def test_dst_two_points_one_local_day(conn):
    add(conn, "weight_g", 1000, "2026-11-01T07:30:00Z")  # Nov 1 00:30 PDT
    add(conn, "weight_g", 1010, "2026-11-02T07:30:00Z")  # Nov 1 23:30 PST
    g = growth(conn, "a", LA, date(2026, 11, 2))
    assert len(g.trend_7d) == 1 and g.latest.value == 1010


def test_length_head_latest_and_patient_scoped(conn):
    add(conn, "length_cm", 40.0, "2026-01-10T18:00:00Z")
    add(conn, "length_cm", 41.0, "2026-01-15T18:00:00Z")
    add(conn, "head_cm", 28.0, "2026-01-12T18:00:00Z")
    add(conn, "weight_g", 9999, "2026-01-12T18:00:00Z", key="b")
    g = growth(conn, "a", LA, date(2026, 1, 20))
    assert g.length.value == 41.0 and g.head.value == 28.0
    assert g.latest is None


def test_null_values_skipped(conn):
    conn.execute(
        "INSERT INTO measurements (patient_key, kind, value, at, source) VALUES ('a','weight_g',NULL,'2026-01-19T18:00:00Z','api')"
    )
    assert growth(conn, "a", LA, date(2026, 1, 20)).latest is None


def test_note_repeating_an_earlier_charted_weight_is_not_a_new_weight(conn):
    add(conn, "weight_g", 1500, "2026-01-18T22:00:00Z", "api")
    add(conn, "weight_g", 1530, "2026-01-19T22:00:00Z", "api")
    add(conn, "weight_g", 1530, "2026-01-20T17:00:00Z", "note")  # next morning, copied
    g = growth(conn, "a", LA, date(2026, 1, 20))
    assert (g.latest.value, g.latest.at) == (1530, "2026-01-19T22:00:00Z")
    assert g.change_g == 30


def test_equal_charted_weights_on_two_days_are_both_kept(conn):
    add(conn, "weight_g", 1500, "2026-01-18T22:00:00Z", "api")
    add(conn, "weight_g", 1500, "2026-01-19T22:00:00Z", "api")
    g = growth(conn, "a", LA, date(2026, 1, 20))
    assert len(g.trend_7d) == 2 and g.change_g == 0


def test_note_weight_is_compared_with_the_last_charted_one_only(conn):
    add(conn, "weight_g", 1500, "2026-01-17T22:00:00Z", "api")
    add(conn, "weight_g", 1530, "2026-01-18T22:00:00Z", "api")
    add(conn, "weight_g", 1500, "2026-01-19T17:00:00Z", "note")  # a real drop, not a copy
    g = growth(conn, "a", LA, date(2026, 1, 20))
    assert g.latest.source == "note" and g.change_g == -30
