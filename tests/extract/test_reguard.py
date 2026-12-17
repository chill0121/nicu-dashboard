"""reguard: re-run the current guard on stored pre-guard facts, offline. Synthetic data."""

import json
from datetime import UTC, datetime

import pytest

from nicu.extract import quotes
from nicu.extract import reguard as reguard_mod
from nicu.extract.reguard import ReguardStats, reguard
from nicu.extract.runner import GUARD_KEYS
from nicu.extract.schema import PROMPT_VERSION
from nicu.store.db import connect

from .samples import NOTE, SENTINELS, payload

T1 = datetime(2026, 2, 1, 12, tzinfo=UTC)
AT = "2026-02-01T08:00:00Z"
BAD_WEIGHT = {"kind": "weight_g", "value": 999, "quote": "Weight today 999 g"}


@pytest.fixture
def conn(tmp_path):
    return connect(tmp_path)


def add_note(conn, doc_id, version="v1", key="twin_a", text=NOTE, status="ok"):
    with conn:
        conn.execute(
            "INSERT INTO notes (patient_key, doc_id, doc_version, written_at, status, text)"
            " VALUES (?,?,?,?,?,?) ON CONFLICT (patient_key, doc_id) DO UPDATE SET"
            " doc_version=excluded.doc_version, text=excluded.text, status=excluded.status",
            (key, doc_id, version, AT, status, text),
        )


def add_facts(conn, doc_id, *, raw=None, facts=None, guard=None, version="v1", key="twin_a",
              status="ok", model="m"):
    with conn:
        conn.execute(
            "INSERT INTO note_facts (patient_key, doc_id, doc_version, prompt_version, model,"
            " status, facts_json, raw_json, guard_json, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (key, doc_id, version, PROMPT_VERSION, model, status,
             None if facts is None else json.dumps(facts),
             None if raw is None else json.dumps(raw),
             None if guard is None else json.dumps(guard), T1.isoformat()),
        )


def row(conn, doc_id, key="twin_a", version="v1"):
    r = conn.execute("SELECT * FROM note_facts WHERE patient_key=? AND doc_id=? AND doc_version=?",
                     (key, doc_id, version)).fetchone()
    return dict(r)


def raw_with_bad_weight():
    return payload(measurements=[*payload()["measurements"], BAD_WEIGHT])


def test_reguard_rewrites_facts_from_raw_and_rebuilds_tables(conn):
    add_note(conn, "d1")
    stale = payload(measurements=[], feeds=[])  # what an older, stricter guard kept
    add_facts(conn, "d1", raw=raw_with_bad_weight(), facts=stale,
              guard={**dict.fromkeys(GUARD_KEYS, 0), "measurements": 3, "feeds": 1})
    stats = reguard(conn, ["twin_a"])
    assert isinstance(stats, ReguardStats)
    assert stats.rows_reguarded == 1 and stats.no_raw == 0 and stats.changed_rows == 1
    assert stats.drops_before["measurements"] == 3 and stats.drops_before["feeds"] == 1
    assert stats.drops_after["measurements"] == 1 and stats.drops_after["feeds"] == 0
    assert set(stats.drops_before) == set(stats.drops_after) == set(GUARD_KEYS)
    r = row(conn, "d1")
    facts = json.loads(r["facts_json"])
    assert len(facts["measurements"]) == 2 and len(facts["feeds"]) == 1
    guard = json.loads(r["guard_json"])
    assert guard["measurements"] == 1
    assert guard["reasons"]["measurements"]["out_of_range"] == 0
    assert sum(guard["reasons"]["measurements"].values()) == 1
    assert json.loads(r["raw_json"]) == raw_with_bad_weight()  # raw is never changed
    n = conn.execute("SELECT count(*) FROM measurements WHERE source='note'").fetchone()[0]
    assert n == 2
    assert conn.execute("SELECT count(*) FROM feeds").fetchone()[0] == 1
    assert stats.derived["measurements"] == 2


def test_reguard_is_idempotent(conn):
    add_note(conn, "d1")
    add_facts(conn, "d1", raw=raw_with_bad_weight(), facts=payload(feeds=[]))
    first = reguard(conn, ["twin_a"])
    snapshot = row(conn, "d1")
    second = reguard(conn, ["twin_a"])
    assert first.changed_rows == 1 and second.changed_rows == 0
    assert second.rows_reguarded == 1
    assert second.drops_before == second.drops_after == first.drops_after
    assert row(conn, "d1") == snapshot


def test_rows_without_raw_are_counted_and_untouched(conn):
    add_note(conn, "d1")
    add_facts(conn, "d1", facts=payload(feeds=[]), guard={"feeds": 1})
    before = row(conn, "d1")
    stats = reguard(conn, ["twin_a"])
    assert stats.no_raw == 1 and stats.rows_reguarded == 0 and stats.changed_rows == 0
    assert row(conn, "d1") == before


def test_invalid_raw_is_counted_and_untouched(conn):
    add_note(conn, "d1")
    add_facts(conn, "d1", raw={"author_role": "not a role"}, facts=payload())
    before = row(conn, "d1")
    stats = reguard(conn, ["twin_a"])
    assert stats.invalid_raw == 1 and stats.rows_reguarded == 0
    assert row(conn, "d1") == before


def test_only_ok_rows_of_the_current_version_and_selected_patients(conn):
    add_note(conn, "cur", version="v2")
    add_facts(conn, "cur", raw=raw_with_bad_weight(), facts=payload(feeds=[]), version="v2")
    add_facts(conn, "cur", raw=raw_with_bad_weight(), facts=payload(feeds=[]), version="v1")
    add_note(conn, "refused")
    add_facts(conn, "refused", status="refused")
    add_note(conn, "gone", status="no_content", text=None)
    add_facts(conn, "gone", raw=raw_with_bad_weight(), facts=payload(feeds=[]))
    add_note(conn, "b1", key="twin_b")
    add_facts(conn, "b1", key="twin_b", raw=raw_with_bad_weight(), facts=payload(feeds=[]))
    old_v1, gone, b1 = row(conn, "cur", version="v1"), row(conn, "gone"), row(conn, "b1", "twin_b")
    stats = reguard(conn, ["twin_a"])
    assert stats.rows_reguarded == 1 and stats.changed_rows == 1
    assert row(conn, "cur", version="v1") == old_v1
    assert row(conn, "gone") == gone and row(conn, "b1", "twin_b") == b1


def test_reguard_uses_the_current_guard_code(conn, monkeypatch):
    add_note(conn, "d1")
    add_facts(conn, "d1", raw=payload(), facts=payload())
    real = quotes.guard_details

    def stricter(facts, text):
        return real(facts.model_copy(update={"events": []}), text)

    monkeypatch.setattr(reguard_mod, "guard_details", stricter)
    stats = reguard(conn, ["twin_a"])
    assert stats.changed_rows == 1
    assert json.loads(row(conn, "d1")["facts_json"])["events"] == []


def test_stats_are_counts_only(conn):
    add_note(conn, "d1")
    add_facts(conn, "d1", raw=raw_with_bad_weight(), facts=payload())
    stats = reguard(conn, ["twin_a"])
    rendered = repr(stats) + str(stats) + json.dumps(stats.as_dict())
    for s in SENTINELS:
        assert s not in rendered
    assert "Weight" not in rendered and "999" not in rendered
    assert list(stats.as_dict()) == ["rows_reguarded", "no_raw", "invalid_raw", "changed_rows",
                                     "drops_before", "drops_after", "derived"]
