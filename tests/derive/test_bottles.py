"""Bottle amounts from the newest note that states them (invented data only)."""
from datetime import UTC, datetime

import pytest

from nicu.derive.feeding import latest_bottles
from nicu.store.db import connect

NOW = datetime(2026, 6, 10, 16, 15, tzinfo=UTC)


@pytest.fixture
def conn(tmp_path):
    return connect(tmp_path / "data")


def feed(conn, doc, at, ml, quote, route="not_stated"):
    conn.execute("INSERT INTO feeds (patient_key, doc_id, at, volume_ml, route, quote) VALUES ('a',?,?,?,?,?)",
                 (doc, at, ml, route, quote))
    conn.commit()


def test_all_bottles_of_the_newest_note(conn):
    feed(conn, "old", "2026-06-10T08:00:00Z", 12, "Nippled 12 ml")
    for v in (22, 7, 7, 22):
        feed(conn, "new", "2026-06-10T14:00:00Z", v, "Nippled 22ml, 7 ml, 7 ml, and 22 ml.")
    b = latest_bottles(conn, "a", NOW)
    assert b.volumes == [22, 7, 7, 22] and b.total_ml == 58 and b.doc_id == "new"


def test_equal_amounts_read_only_once_are_taken_from_the_words(conn):
    for v in (22, 7):
        feed(conn, "n", "2026-06-10T14:00:00Z", v, "Nippled 22ml, 7 ml, 7 ml, and 22 ml.")
    assert latest_bottles(conn, "a", NOW).volumes == [22, 7, 7, 22]


@pytest.mark.parametrize("quote", ["drank 30 mL from a Dr. Brown bottle", "took 30 mL PO",
                                   "30 mL by mouth", "bottle fed 30 mL"])
def test_words_that_mean_a_bottle(conn, quote):
    feed(conn, "n", "2026-06-10T14:00:00Z", 30, quote)
    assert latest_bottles(conn, "a", NOW).total_ml == 30


def test_a_bottle_part_named_beside_the_whole_feed_keeps_only_the_read_amount(conn):
    feed(conn, "n", "2026-06-10T14:00:00Z", 30, "Nippled 30 mL of 60 mL, remainder by gavage")
    assert latest_bottles(conn, "a", NOW).volumes == [30]


def test_tube_unclear_old_or_future_feeds_are_not_bottles(conn):
    feed(conn, "t", "2026-06-10T14:00:00Z", 40, "40 mL gavage", route="tube")
    feed(conn, "u", "2026-06-10T14:30:00Z", 40, "tolerated 40 mL")
    feed(conn, "o", "2026-06-08T14:00:00Z", 10, "Nippled 10 mL")
    feed(conn, "f", "2026-06-10T20:00:00Z", 10, "Nippled 10 mL")
    assert latest_bottles(conn, "a", NOW) is None
