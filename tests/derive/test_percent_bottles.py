"""Bottles a nurse writes as percentages of the ordered feed (invented data only)."""
from datetime import UTC, datetime

import pytest

from nicu.derive.feeding import latest_bottles
from nicu.store.db import connect

TZ, NOW = "America/Los_Angeles", datetime(2031, 3, 20, 20, 0, tzinfo=UTC)
NIGHT, DAY = "2031-03-20T13:00:00Z", "2031-03-20T18:00:00Z"  # 6 AM, 11 AM
TEXT = "Cue-based PO feeding. PO attempts x 3; intake of 50%, 25%, & 80%. No emesis."


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path)
    yield c
    c.close()


def note(c, text, at=NIGHT, role="nurse", doc="n"):
    c.execute("INSERT INTO notes (patient_key, doc_id, written_at, status, text) VALUES ('a',?,?,'ok',?)", (doc, at, text))
    c.execute("INSERT INTO visits VALUES ('a',?,?,?)", (doc, at, role))


def order(c, ml=40, at="2031-03-19T20:00:00Z"):
    c.execute("INSERT INTO feeding_orders (patient_key, doc_id, at, volume_ml, route) VALUES ('a',?,?,?,'tube')",
              (f"o{at}", at, ml))


def bottle(c, ml, quote, at=DAY, doc="s"):
    c.execute("INSERT INTO feeds (patient_key, doc_id, at, volume_ml, route, quote) VALUES ('a',?,?,?,'not_stated',?)",
              (doc, at, ml, quote))


def test_a_percentage_for_each_bottle_is_turned_into_ml(conn):
    order(conn)
    note(conn, TEXT)
    b = latest_bottles(conn, "a", NOW, TZ)
    assert (b.volumes, b.percents, b.feed_ml, b.total_ml) == ([20, 10, 32], [50, 25, 80], 40, 62)


def test_one_attempt_with_one_percentage(conn):
    order(conn)
    note(conn, "PO attempt x1, intake of 30%.")
    assert latest_bottles(conn, "a", NOW, TZ).volumes == [12]


@pytest.mark.parametrize("text", [
    "Nippled 9% in 12 hour shift, and 7% in the past 24 hours.", "Nippled 6% of feeds.", "PO intake 30%.",
    "PO attempts x 2; intake of 50%, 25%, & 80%.", "FiO2 weaned 30%, 25%, 21%.", "PO 30% average, 20% before.",
    "PO attempts x 2; intake of 50%, 250%."])
def test_averages_and_unclear_percentages_are_not_bottles(conn, text):
    order(conn)
    note(conn, text)
    assert latest_bottles(conn, "a", NOW, TZ) is None


def test_the_feed_size_in_force_when_the_note_was_written_is_used(conn):
    order(conn, 40)
    order(conn, 60, at="2031-03-20T19:00:00Z")  # later than the note
    note(conn, TEXT)
    assert latest_bottles(conn, "a", NOW, TZ).feed_ml == 40


def test_no_order_other_authors_and_old_notes_give_nothing(conn):
    note(conn, TEXT)
    assert latest_bottles(conn, "a", NOW, TZ) is None
    order(conn)
    conn.execute("UPDATE visits SET role='speech_therapy'")
    assert latest_bottles(conn, "a", NOW, TZ) is None


def test_stated_ml_in_the_same_note_wins(conn):
    order(conn)
    note(conn, TEXT + " Nippled 21 mL")
    bottle(conn, 21, "Nippled 21 mL", at=NIGHT, doc="n")
    b = latest_bottles(conn, "a", NOW, TZ)
    assert b.volumes == [21] and b.percents == []


def test_they_stay_visible_beside_a_later_bottle(conn):
    order(conn)
    note(conn, TEXT)
    bottle(conn, 17, "Bottle 17 mL")
    b = latest_bottles(conn, "a", NOW, TZ)
    assert b.volumes == [17] and b.earlier.percents == [50, 25, 80]
