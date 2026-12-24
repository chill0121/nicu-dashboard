"""Feed lengths a doctor's plan gives with a date (invented text)."""
from datetime import UTC, date, datetime

import pytest

from nicu.derive.feedplan import dated_lengths, order_minutes
from nicu.derive.glucose import feed_changes
from nicu.store.db import connect

TZ, NOW = "America/Los_Angeles", datetime(2031, 3, 20, 23, 0, tzinfo=UTC)


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path)
    yield c
    c.close()


def note(c, day, text="", minutes=None, role="physician_neonatology", hour=20):
    doc, at = f"n{day}-{hour}", datetime(2031, 3, day, hour, tzinfo=UTC).isoformat()
    c.execute("INSERT INTO notes (patient_key, doc_id, written_at, status, text) VALUES ('a',?,?,'ok',?)", (doc, at, text))
    c.execute("INSERT INTO visits VALUES ('a',?,?,?)", (doc, at, role))
    if minutes:
        c.execute("INSERT INTO feeding_orders (patient_key, doc_id, at, duration_min, route) VALUES ('a',?,?,?,'tube')",
                  (doc, at, minutes))
    return doc


@pytest.mark.parametrize("line,minutes", [
    ("- Feeds over 45 min on 3/18", 45), ("- 45 min feeds 3/18 for reflux, later 30 minutes", 45),
    ("- Keep feeds over 70 min, compress to 45 min 3/18 and check", 45)])
def test_a_dated_length_is_read(conn, line, minutes):
    note(conn, 18, line)
    assert [(x.day, x.minutes) for x in dated_lengths(conn, "a", TZ, NOW)] == [(date(2031, 3, 18), minutes)]


@pytest.mark.parametrize("line", ["- Feeds over 45 min", "- Consider feeds over 45 min on 3/18",
                                  "- Music for 45 min on 3/18", "- Feeds over 45 min on 3/29"])
def test_undated_unsure_unrelated_or_future_text_is_not_a_change(conn, line):
    note(conn, 18, line)
    assert dated_lengths(conn, "a", TZ, NOW) == []


def test_only_doctors_state_the_plan(conn):
    note(conn, 18, "- Feeds over 45 min on 3/18", role="speech_therapy")
    assert dated_lengths(conn, "a", TZ, NOW) == []


def test_the_plan_beats_an_order_that_has_not_been_updated(conn):
    note(conn, 17, "", 70)
    doc = note(conn, 18, "- Feeds over 45 min on 3/18", 70)
    x = order_minutes(conn, "a", TZ, NOW, doc, 70)
    assert (x.minutes, x.day) == (45, date(2031, 3, 18))
    later = note(conn, 19, "- Feeds over 45 min on 3/18", 70)
    assert order_minutes(conn, "a", TZ, NOW, later, 70).minutes == 45


def test_an_order_changed_after_the_plan_wins(conn):
    note(conn, 17, "", 70)
    note(conn, 18, "- Feeds over 45 min on 3/18", 45)
    doc = note(conn, 20, "- Feeds over 45 min on 3/18", 30)
    assert order_minutes(conn, "a", TZ, NOW, doc, 30) is None


def test_the_chart_dates_changes_from_the_plan(conn):
    note(conn, 16, "", 70)
    note(conn, 17, "- Feeds over 45 min on 3/17", 70)  # the order is still the old one
    note(conn, 18, "- Feeds over 60 min", 60)
    note(conn, 19, "- Feeds over 60 min", 60)
    note(conn, 20, "- Feeds over 45 min on 3/20", 60)
    got = [(x.day.day, x.text) for x in feed_changes(conn, "a", TZ, NOW)]
    assert got == [(17, "Tube feeds shortened from 70 to 45 minutes"),
                   (18, "Tube feeds lengthened from 45 to 60 minutes"),
                   (20, "Tube feeds shortened from 60 to 45 minutes")]


def test_the_chart_keeps_the_plan_while_the_order_stays_old(conn):
    note(conn, 17, "", 70)
    for d in (18, 19, 20):
        note(conn, d, "- Feeds over 45 min on 3/18", 70)
    assert [x.day.day for x in feed_changes(conn, "a", TZ, NOW)] == [18]
