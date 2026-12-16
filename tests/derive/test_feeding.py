import pytest

from nicu.derive.feeding import latest_feeding
from nicu.store.db import connect


@pytest.fixture
def conn(tmp_path):
    return connect(tmp_path / "data")


def add(conn, doc, at, vol=None, dur=None, route=None, milk=None, idfs=None, key="a"):
    conn.execute(
        "INSERT INTO feeds (patient_key, doc_id, at, volume_ml, duration_min, route, milk, idfs_text, quote)"
        " VALUES (?,?,?,?,?,?,?,?,'q')",
        (key, doc, at, vol, dur, route, milk, idfs),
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
    assert f.duration_min is None and f.route is None and f.milk is None and f.idfs_text is None


def test_idfs_text_verbatim(conn):
    add(conn, "d1", "2026-01-02T10:00:00Z", idfs="  IDFS 3 / cue-based ")
    assert latest_feeding(conn, "a").idfs_text == "  IDFS 3 / cue-based "


def test_tie_goes_to_latest_doc(conn):
    add(conn, "d1", "2026-01-02T10:00:00Z", vol=1)
    add(conn, "d9", "2026-01-02T10:00:00Z", vol=9)
    add(conn, "d5", "2026-01-02T10:00:00Z", vol=5)
    assert latest_feeding(conn, "a").doc_id == "d9"


def test_null_at_ignored_and_patient_scoped(conn):
    add(conn, "d1", None, vol=1)
    add(conn, "d2", "2026-01-02T10:00:00Z", vol=2, key="b")
    assert latest_feeding(conn, "a") is None
