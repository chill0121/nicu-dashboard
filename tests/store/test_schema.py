import sqlite3

import pytest

from nicu.store import db
from nicu.store.db import FACT_DERIVED, RAW_DERIVED, SCHEMA, connect

NEW_TABLES = (
    "measurements",
    "labs",
    "stay",
    "notes",
    "note_facts",
    "feeds",
    "brady_events",
    "visits",
    "note_events",
    "resp_support",
    "idfs_scores",
    "feeding_orders",
    "intakes",
    "brady_status",
    "followup_review",
)
PERSISTENT = (
    "raw_resources",
    "sync_runs",
    "sync_patient_results",
    "note_extractions",
    "note_facts",
    "followup_review",
)
PLAN1_TABLES = ("raw_resources", "sync_runs", "sync_patient_results", "note_extractions")


def table_names(conn):
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {r[0] for r in rows}


def test_connect_creates_all_tables_on_new_db(tmp_path):
    conn = connect(tmp_path)
    names = table_names(conn)
    for t in PLAN1_TABLES + NEW_TABLES:
        assert t in names
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(measurements)")}
    assert {"patient_key", "kind", "value", "unit", "at", "source", "source_id", "quote"} <= cols


def test_connect_adds_tables_to_a_plan1_database(tmp_path):
    plan1 = SCHEMA.split("CREATE TABLE IF NOT EXISTS measurements")[0]
    # Keep only the Plan 1 DDL statements.
    plan1 = ";".join(s for s in plan1.split(";") if any(t in s for t in PLAN1_TABLES)) + ";"
    tmp_path.chmod(0o700)
    raw = sqlite3.connect(tmp_path / "nicu.db")
    raw.executescript(plan1)
    raw.execute(
        "INSERT INTO raw_resources VALUES ('twin_a','Observation','o1','h1','{}',"
        "'2026-01-01T00:00:00Z','2026-01-01T00:00:00Z',1)"
    )
    raw.commit()
    raw.close()
    before = table_names(sqlite3.connect(tmp_path / "nicu.db"))
    assert "measurements" not in before

    conn = connect(tmp_path)
    names = table_names(conn)
    for t in PLAN1_TABLES + NEW_TABLES:
        assert t in names
    rows = conn.execute("SELECT patient_key, resource_id, json FROM raw_resources").fetchall()
    assert [tuple(r) for r in rows] == [("twin_a", "o1", "{}")]


def test_derived_groups_are_disjoint_and_exclude_persistent_tables():
    assert db.RAW_DERIVED == ("labs", "stay", "notes")
    assert db.FACT_DERIVED == ("feeds", "brady_events", "visits", "note_events", "resp_support",
                               "idfs_scores", "feeding_orders", "intakes", "brady_status",
                               "oral_totals", "care_status")
    assert not set(RAW_DERIVED) & set(FACT_DERIVED)
    assert not (set(RAW_DERIVED) | set(FACT_DERIVED)) & set(PERSISTENT)
    assert "measurements" not in RAW_DERIVED + FACT_DERIVED


def test_note_facts_gains_guard_json_on_an_older_database(tmp_path):
    old = SCHEMA.replace("    created_at TEXT NOT NULL,\n    guard_json TEXT,\n", "    created_at TEXT NOT NULL,\n")
    assert "guard_json" not in old.split("CREATE TABLE IF NOT EXISTS note_facts")[1].split(");")[0]
    tmp_path.chmod(0o700)
    raw = sqlite3.connect(tmp_path / "nicu.db")
    raw.executescript(old)
    raw.close()
    conn = connect(tmp_path)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(note_facts)")}
    assert "guard_json" in cols
    connect(tmp_path)  # idempotent


def test_note_facts_gains_attempts_on_an_older_database(tmp_path):
    old = SCHEMA.replace("    guard_json TEXT,\n    attempts INTEGER,\n", "")
    assert "attempts" not in old.split("CREATE TABLE IF NOT EXISTS note_facts")[1].split(");")[0]
    tmp_path.chmod(0o700)
    raw = sqlite3.connect(tmp_path / "nicu.db")
    raw.executescript(old)
    raw.close()
    conn = connect(tmp_path)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(note_facts)")}
    assert {"guard_json", "attempts"} <= cols


def test_add_column_tolerates_a_concurrent_migration(tmp_path):
    conn = connect(tmp_path)
    calls = []

    class Racing:
        """The column check says missing; the ALTER then finds another process added it."""

        def __init__(self, real):
            self.real = real

        def execute(self, sql, *a):
            if sql.startswith("PRAGMA table_info") and not calls:
                calls.append(sql)
                return iter([])
            return self.real.execute(sql, *a)

        def __enter__(self):
            return self.real.__enter__()

        def __exit__(self, *exc):
            return self.real.__exit__(*exc)

    db._add_column(Racing(conn), "note_facts", "attempts", "INTEGER")  # no raise
    with pytest.raises(sqlite3.OperationalError):
        db._add_column(Racing(conn), "no_such_table", "x", "INTEGER")


def test_note_facts_gains_raw_json_on_an_older_database(tmp_path):
    old = SCHEMA.replace("    raw_json TEXT,\n", "")
    assert "raw_json" not in old
    tmp_path.chmod(0o700)
    raw = sqlite3.connect(tmp_path / "nicu.db")
    raw.executescript(old)
    raw.execute(
        "INSERT INTO note_facts (patient_key, doc_id, doc_version, prompt_version, model, status,"
        " facts_json, created_at) VALUES ('twin_a','d1','v1','p','m','ok','{}','t')"
    )
    raw.commit()
    raw.close()
    conn = connect(tmp_path)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(note_facts)")}
    assert "raw_json" in cols
    row = conn.execute("SELECT facts_json, raw_json FROM note_facts").fetchone()
    assert row["facts_json"] == "{}" and row["raw_json"] is None
    connect(tmp_path)  # idempotent


V1_BRADY = """CREATE TABLE brady_events (
    patient_key TEXT NOT NULL, doc_id TEXT NOT NULL, at TEXT, count INTEGER, time_text TEXT,
    stimulation TEXT, period_text TEXT, quote TEXT);
CREATE TABLE feeds (
    patient_key TEXT NOT NULL, doc_id TEXT NOT NULL, at TEXT, volume_ml REAL, duration_min REAL,
    route TEXT, milk TEXT, idfs_text TEXT, quote TEXT);"""


def test_facts_v1_database_gains_v2_columns_and_tables(tmp_path):
    tmp_path.chmod(0o700)
    raw = sqlite3.connect(tmp_path / "nicu.db")
    raw.executescript(V1_BRADY)
    raw.execute("INSERT INTO brady_events (patient_key, doc_id, count) VALUES ('twin_a','d1',2)")
    raw.commit()
    raw.close()
    conn = connect(tmp_path)
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(brady_events)")}
    assert {"event_date_text", "count_stated"} <= cols
    row = conn.execute("SELECT count, event_date_text, count_stated FROM brady_events").fetchone()
    assert tuple(row) == (2, None, None)
    assert {"idfs_scores", "feeding_orders", "intakes", "brady_status"} <= table_names(conn)
    # the v1 feeds.idfs_text column stays (unused); inserts without it still work
    conn.execute("INSERT INTO feeds (patient_key, doc_id, at, volume_ml, duration_min, route, milk,"
                 " quote) VALUES ('twin_a','d1',NULL,1,1,'tube','mother','q')")
    connect(tmp_path)  # idempotent
