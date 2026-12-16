"""Database connection and schema."""

import os
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS raw_resources (
    patient_key TEXT NOT NULL,
    resource_type TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    version_hash TEXT NOT NULL,
    json TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    seq INTEGER NOT NULL,
    PRIMARY KEY (patient_key, resource_type, resource_id, version_hash)
);
CREATE TABLE IF NOT EXISTS sync_runs (
    id INTEGER PRIMARY KEY,
    trigger TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT
);
CREATE TABLE IF NOT EXISTS sync_patient_results (
    run_id INTEGER NOT NULL REFERENCES sync_runs(id),
    patient_key TEXT NOT NULL,
    status TEXT NOT NULL,
    new_count INTEGER NOT NULL,
    changed_count INTEGER NOT NULL,
    unchanged_count INTEGER NOT NULL,
    unavailable_json TEXT NOT NULL,
    error TEXT
);
CREATE TABLE IF NOT EXISTS note_extractions (
    patient_key TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    text_hash TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    model TEXT NOT NULL,
    status TEXT NOT NULL,
    extraction_json TEXT,
    created_at TEXT NOT NULL,
    max_tokens INTEGER,
    UNIQUE (patient_key, doc_id, text_hash, prompt_version, model)
);
"""


def connect(data_dir: Path) -> sqlite3.Connection:
    data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(data_dir, 0o700)
    db_path = data_dir / "nicu.db"
    if not db_path.exists():
        os.close(os.open(db_path, os.O_CREAT | os.O_WRONLY, 0o600))
    os.chmod(db_path, 0o600)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(note_extractions)")}
    if "max_tokens" not in cols:
        with conn:
            conn.execute("ALTER TABLE note_extractions ADD COLUMN max_tokens INTEGER")
