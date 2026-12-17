from datetime import UTC, datetime

import pytest

from nicu.derive.feeding import (
    FeedingCard,
    FeedingOrderView,
    IdfsView,
    IntakeView,
    feeding_card,
    latest_feeding,
)
from nicu.store.db import connect


@pytest.fixture
def conn(tmp_path):
    return connect(tmp_path / "data")


def add(conn, doc, at, vol=None, dur=None, route=None, milk=None, key="a"):
    conn.execute(
        "INSERT INTO feeds (patient_key, doc_id, at, volume_ml, duration_min, route, milk, quote)"
        " VALUES (?,?,?,?,?,?,?,'q')",
        (key, doc, at, vol, dur, route, milk),
    )


def add_idfs(conn, doc, at, readiness, quality, key="a"):
    conn.execute(
        "INSERT INTO idfs_scores (patient_key, doc_id, at, readiness, quality, quote)"
        " VALUES (?,?,?,?,?,'q')",
        (key, doc, at, readiness, quality),
    )


def test_none_when_no_feeds(conn):
    assert latest_feeding(conn, "a") is None


def test_latest_by_at(conn):
    add(conn, "d1", "2026-01-02T10:00:00Z", vol=20)
    add(conn, "d2", "2026-01-02T14:00:00Z", vol=30)
    add(conn, "d3", "2026-01-02T12:00:00Z", vol=25)
    f = latest_feeding(conn, "a")
    assert f.volume_ml == 30 and f.doc_id == "d2" and f.source == "note"


def test_missing_duration_stays_none(conn):
    add(conn, "d1", "2026-01-02T10:00:00Z", vol=20)
    f = latest_feeding(conn, "a")
    assert f.duration_min is None and f.route is None and f.milk is None
    assert f.idfs_readiness is None and f.idfs_quality is None and f.idfs_at is None


def test_idfs_from_the_latest_idfs_entry_by_note_time(conn):
    add(conn, "d1", "2026-01-02T10:00:00Z", vol=20)
    add_idfs(conn, "n1", "2026-01-02T08:00:00Z", 1, 2)
    add_idfs(conn, "n3", "2026-01-02T16:00:00Z", 2, None)  # after the feed: still the latest
    add_idfs(conn, "n2", "2026-01-02T12:00:00Z", 3, 4)
    add_idfs(conn, "nx", None, 5, 4)  # no time: ignored
    add_idfs(conn, "nb", "2026-01-03T12:00:00Z", 5, 4, key="b")  # other patient
    f = latest_feeding(conn, "a")
    assert (f.idfs_readiness, f.idfs_quality, f.idfs_at) == (2, None, "2026-01-02T16:00:00Z")


def test_idfs_tie_goes_to_latest_doc(conn):
    add(conn, "d1", "2026-01-02T10:00:00Z", vol=20)
    add_idfs(conn, "n1", "2026-01-02T08:00:00Z", 1, 1)
    add_idfs(conn, "n9", "2026-01-02T08:00:00Z", 4, 3)
    assert latest_feeding(conn, "a").idfs_readiness == 4


def test_tie_goes_to_latest_doc(conn):
    add(conn, "d1", "2026-01-02T10:00:00Z", vol=1)
    add(conn, "d9", "2026-01-02T10:00:00Z", vol=9)
    add(conn, "d5", "2026-01-02T10:00:00Z", vol=5)
    assert latest_feeding(conn, "a").doc_id == "d9"


def test_null_at_ignored_and_patient_scoped(conn):
    add(conn, "d1", None, vol=1)
    add(conn, "d2", "2026-01-02T10:00:00Z", vol=2, key="b")
    assert latest_feeding(conn, "a") is None


LA = "America/Los_Angeles"
NOW = datetime(2026, 1, 3, 4, 0, tzinfo=UTC)


def add_order(conn, doc, at, key="a", **kw):
    cols = {"cal_per_oz": None, "milk": None, "fortifier": None, "route": None,
            "volume_ml": None, "duration_min": None, "ml_per_kg_day": None,
            "interval_hours": None, **kw}
    conn.execute(
        f"INSERT INTO feeding_orders (patient_key, doc_id, at, {', '.join(cols)}, quote)"
        f" VALUES (?,?,?,{','.join('?' * len(cols))},'q')",
        (key, doc, at, *cols.values()),
    )


def add_intake(conn, doc, at, total, per_kg, key="a"):
    conn.execute(
        "INSERT INTO intakes (patient_key, doc_id, at, total_ml, ml_per_kg, quote)"
        " VALUES (?,?,?,?,?,'q')",
        (key, doc, at, total, per_kg),
    )


def test_card_empty(conn):
    assert feeding_card(conn, "a", LA, NOW) == FeedingCard(None, None, None, None)


def test_card_latest_order_as_stored_and_labelled_ordered(conn):
    add_order(conn, "m1", "2026-01-01T18:00:00Z", cal_per_oz=22, volume_ml=20)
    add_order(conn, "m2", "2026-01-02T18:00:00Z", cal_per_oz=24, milk="mother",
              fortifier="hmf", route="tube", volume_ml=24, duration_min=60)
    add_order(conn, "m0", "2026-01-02T10:00:00Z", cal_per_oz=20)
    add_order(conn, "mb", "2026-01-02T20:00:00Z", cal_per_oz=30, key="b")
    o = feeding_card(conn, "a", LA, NOW).order
    assert o == FeedingOrderView(
        cal_per_oz=24, milk="mother", fortifier="hmf", route="tube", volume_ml=24,
        duration_min=60, ml_per_kg_day=None, interval_hours=None,
        at="2026-01-02T18:00:00Z", doc_id="m2",
    )
    assert o.kind == "ordered" and o.source == "note"


def test_card_latest_feed_idfs_and_intake(conn):
    add(conn, "d1", "2026-01-02T10:00:00Z", dur=90, route="not_stated")
    add_idfs(conn, "n1", "2026-01-02T12:00:00Z", 2, 3)
    add_idfs(conn, "n0", "2026-01-02T08:00:00Z", 1, 1)
    add_intake(conn, "m1", "2026-01-01T18:00:00Z", 150, 120.0)
    add_intake(conn, "m2", "2026-01-02T18:00:00Z", 192, 145.5)
    card = feeding_card(conn, "a", LA, NOW)
    assert card.latest_feed == latest_feeding(conn, "a")
    assert card.latest_feed.route == "not_stated" and card.latest_feed.duration_min == 90
    assert card.idfs == IdfsView(readiness=2, quality=3, at="2026-01-02T12:00:00Z", doc_id="n1")
    assert card.intake == IntakeView(total_ml=192, ml_per_kg=145.5,
                                     at="2026-01-02T18:00:00Z", doc_id="m2")


def test_card_ignores_rows_after_now_and_without_time(conn):
    add_order(conn, "m1", "2026-01-02T18:00:00Z", cal_per_oz=24)
    add_order(conn, "late", "2026-01-03T05:00:00Z", cal_per_oz=30)
    add_order(conn, "nt", None, cal_per_oz=27)
    add_intake(conn, "late", "2026-01-03T05:00:00Z", 1, 1)
    add_idfs(conn, "late", "2026-01-03T05:00:00Z", 5, 4)
    add(conn, "late", "2026-01-03T05:00:00Z", vol=99)
    card = feeding_card(conn, "a", LA, NOW)
    assert card.order.doc_id == "m1"
    assert card.intake is None and card.idfs is None and card.latest_feed is None


def test_card_ties_go_to_latest_doc(conn):
    add_order(conn, "m1", "2026-01-02T18:00:00Z", cal_per_oz=22)
    add_order(conn, "m9", "2026-01-02T18:00:00Z", cal_per_oz=24)
    assert feeding_card(conn, "a", LA, NOW).order.doc_id == "m9"


def test_card_naive_now_raises(conn):
    with pytest.raises(ValueError, match="timezone-aware"):
        feeding_card(conn, "a", LA, datetime(2026, 1, 3))


def test_card_reads_naive_times_as_utc_and_skips_garbage(conn):
    add_order(conn, "m1", "2026-01-02T18:00:00", cal_per_oz=24)
    add_order(conn, "zz", "not a time", cal_per_oz=30)
    assert feeding_card(conn, "a", LA, NOW).order.doc_id == "m1"


# --- fix round M4, M5 -------------------------------------------------------------


def test_several_rows_in_one_note_pick_the_last_inserted(conn):
    add_intake(conn, "m1", "2026-01-02T18:00:00Z", 150, 120.0)
    add_intake(conn, "m1", "2026-01-02T18:00:00Z", 192, 145.5)
    add_idfs(conn, "n1", "2026-01-02T12:00:00Z", 4, 3)
    add_idfs(conn, "n1", "2026-01-02T12:00:00Z", 2, 2)
    card = feeding_card(conn, "a", LA, NOW)
    assert card.intake.total_ml == 192 and card.idfs.readiness == 2
    add(conn, "d1", "2026-01-02T10:00:00Z", vol=20)
    add(conn, "d1", "2026-01-02T10:00:00Z", vol=25)
    assert latest_feeding(conn, "a").volume_ml == 25
    assert latest_feeding(conn, "a").idfs_readiness == 2


def test_order_older_than_seven_days_is_not_current(conn):
    add_order(conn, "m1", "2025-12-27T04:00:00Z", cal_per_oz=24)  # exactly 7 days before NOW
    assert feeding_card(conn, "a", LA, NOW).order.doc_id == "m1"
    conn.execute("DELETE FROM feeding_orders")
    add_order(conn, "m0", "2025-12-27T03:59:59Z", cal_per_oz=24)
    assert feeding_card(conn, "a", LA, NOW).order is None
