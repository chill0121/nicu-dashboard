import sqlite3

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
    assert db.FACT_DERIVED == ("feeds", "brady_events", "visits", "note_events", "resp_support")
    assert not set(RAW_DERIVED) & set(FACT_DERIVED)
    assert not (set(RAW_DERIVED) | set(FACT_DERIVED)) & set(PERSISTENT)
    assert "measurements" not in RAW_DERIVED + FACT_DERIVED
