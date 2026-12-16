from datetime import UTC, datetime, timedelta

import pytest

from nicu.derive.visits import last_seen
from nicu.store.db import connect

NOW = datetime(2026, 6, 10, 16, 0, tzinfo=UTC)


@pytest.fixture
def conn(tmp_path):
    return connect(tmp_path / "data")


def add(conn, doc, at, role, key="a"):
    with conn:
        conn.execute(
            "INSERT INTO visits (patient_key, doc_id, at, role) VALUES (?,?,?,?)",
            (key, doc, at, role),
        )


def test_empty(conn):
    assert last_seen(conn, "a", NOW) == {}


def test_most_recent_per_role(conn):
    add(conn, "d1", "2026-06-08T10:00:00Z", "speech_therapy")
    add(conn, "d2", "2026-06-09T10:00:00Z", "speech_therapy")
    add(conn, "d3", "2026-06-07T10:00:00Z", "speech_therapy")
    add(conn, "d4", "2026-06-05T10:00:00Z", "lactation")
    assert last_seen(conn, "a", NOW) == {
        "speech_therapy": datetime(2026, 6, 9, 10, tzinfo=UTC),
        "lactation": datetime(2026, 6, 5, 10, tzinfo=UTC),
    }


def test_ignores_other_and_unknown(conn):
    add(conn, "d1", "2026-06-08T10:00:00Z", "other")
    add(conn, "d2", "2026-06-08T10:00:00Z", "unknown")
    add(conn, "d3", "2026-06-08T10:00:00Z", "nurse")
    assert set(last_seen(conn, "a", NOW)) == {"nurse"}


def test_ignores_null_time_future_and_other_patient(conn):
    add(conn, "d1", None, "dietitian")
    add(conn, "d2", "2026-06-11T10:00:00Z", "pharmacy")
    add(conn, "d3", "2026-06-08T10:00:00Z", "radiology", key="b")
    assert last_seen(conn, "a", NOW) == {}


def test_mixed_offsets_compare_as_instants(conn):
    # Text order would pick "...20:00:00Z"; the instants say the -07:00 one is later.
    add(conn, "d1", "2026-06-09T20:00:00Z", "nurse")
    add(conn, "d2", "2026-06-09T15:00:00-07:00", "nurse")  # 22:00Z, later
    assert last_seen(conn, "a", NOW)["nurse"] == datetime(2026, 6, 9, 22, tzinfo=UTC)


def test_naive_stored_time_raises(conn):
    add(conn, "d1", "2026-06-09T20:00:00", "nurse")
    with pytest.raises(ValueError, match="timezone-aware"):
        last_seen(conn, "a", NOW)


def test_naive_now_raises(conn):
    with pytest.raises(ValueError, match="timezone-aware"):
        last_seen(conn, "a", datetime(2026, 6, 10, 9, 15))


def test_returns_utc(conn):
    add(conn, "d1", "2026-06-09T22:00:00+02:00", "nurse")
    got = last_seen(conn, "a", NOW)["nurse"]
    assert got == datetime(2026, 6, 9, 20, tzinfo=UTC)
    assert got.utcoffset() == timedelta(0) and got.tzinfo is UTC
