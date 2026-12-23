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

CREATE TABLE IF NOT EXISTS measurements (
    patient_key TEXT NOT NULL,
    kind TEXT NOT NULL,
    value REAL,
    unit TEXT,
    at TEXT NOT NULL,
    source TEXT NOT NULL,
    source_id TEXT,
    quote TEXT
);
CREATE INDEX IF NOT EXISTS idx_measurements_patient_kind_at
    ON measurements (patient_key, kind, at);
CREATE TABLE IF NOT EXISTS labs (
    patient_key TEXT NOT NULL,
    resource_id TEXT,
    code TEXT,
    name TEXT,
    value REAL,
    value_text TEXT,
    unit TEXT,
    flag TEXT,
    at TEXT NOT NULL,
    ref_low REAL,
    ref_high REAL,
    first_seen TEXT
);
CREATE INDEX IF NOT EXISTS idx_labs_patient_at ON labs (patient_key, at);
CREATE TABLE IF NOT EXISTS stay (
    patient_key TEXT PRIMARY KEY,
    admitted_at TEXT,
    discharged_at TEXT
);
CREATE TABLE IF NOT EXISTS notes (
    patient_key TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    doc_version TEXT,
    written_at TEXT,
    type_label TEXT,
    api_role_code TEXT,
    api_role_label TEXT,
    status TEXT,
    text TEXT,
    text_hash TEXT,
    first_seen TEXT,
    PRIMARY KEY (patient_key, doc_id)
);
CREATE INDEX IF NOT EXISTS idx_notes_patient_written ON notes (patient_key, written_at);
CREATE TABLE IF NOT EXISTS note_facts (
    patient_key TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    doc_version TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    model TEXT NOT NULL,
    status TEXT NOT NULL,
    facts_json TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER,
    usd REAL,
    created_at TEXT NOT NULL,
    guard_json TEXT,
    attempts INTEGER,
    raw_json TEXT,
    UNIQUE (patient_key, doc_id, doc_version, prompt_version, model)
);
CREATE TABLE IF NOT EXISTS feeds (
    patient_key TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    at TEXT,
    volume_ml REAL,
    duration_min REAL,
    route TEXT,
    milk TEXT,
    quote TEXT
);
CREATE INDEX IF NOT EXISTS idx_feeds_patient_at ON feeds (patient_key, at);
CREATE TABLE IF NOT EXISTS brady_events (
    patient_key TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    at TEXT,
    count INTEGER,
    time_text TEXT,
    stimulation TEXT,
    period_text TEXT,
    quote TEXT,
    event_date_text TEXT,
    count_stated INTEGER,
    kind TEXT
);
CREATE INDEX IF NOT EXISTS idx_brady_events_patient_at ON brady_events (patient_key, at);
CREATE TABLE IF NOT EXISTS brady_status (
    patient_key TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    at TEXT,
    status TEXT,
    quote TEXT
);
CREATE INDEX IF NOT EXISTS idx_brady_status_patient_at ON brady_status (patient_key, at);
CREATE TABLE IF NOT EXISTS idfs_scores (
    patient_key TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    at TEXT,
    readiness INTEGER,
    quality INTEGER,
    quote TEXT
);
CREATE INDEX IF NOT EXISTS idx_idfs_scores_patient_at ON idfs_scores (patient_key, at);
CREATE TABLE IF NOT EXISTS feeding_orders (
    patient_key TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    at TEXT,
    cal_per_oz REAL,
    milk TEXT,
    fortifier TEXT,
    route TEXT,
    volume_ml REAL,
    duration_min REAL,
    ml_per_kg_day REAL,
    interval_hours REAL,
    quote TEXT
);
CREATE INDEX IF NOT EXISTS idx_feeding_orders_patient_at ON feeding_orders (patient_key, at);
CREATE TABLE IF NOT EXISTS intakes (
    patient_key TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    at TEXT,
    total_ml REAL,
    ml_per_kg REAL,
    quote TEXT
);
CREATE INDEX IF NOT EXISTS idx_intakes_patient_at ON intakes (patient_key, at);
CREATE TABLE IF NOT EXISTS visits (
    patient_key TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    at TEXT,
    role TEXT
);
CREATE INDEX IF NOT EXISTS idx_visits_patient_at ON visits (patient_key, at);
CREATE TABLE IF NOT EXISTS note_events (
    patient_key TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    at TEXT,
    category TEXT,
    needs_followup INTEGER NOT NULL DEFAULT 0,
    quote TEXT,
    due_text TEXT,
    topic TEXT
);
CREATE INDEX IF NOT EXISTS idx_note_events_patient_at ON note_events (patient_key, at);
CREATE TABLE IF NOT EXISTS resp_support (
    patient_key TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    at TEXT,
    mode TEXT,
    quote TEXT
);
CREATE INDEX IF NOT EXISTS idx_resp_support_patient_at ON resp_support (patient_key, at);
CREATE TABLE IF NOT EXISTS oral_totals (
    patient_key TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    at TEXT,
    volume_ml REAL,
    percent REAL,
    period TEXT,
    quote TEXT
);
CREATE INDEX IF NOT EXISTS idx_oral_totals_patient_at ON oral_totals (patient_key, at);
CREATE TABLE IF NOT EXISTS care_status (
    patient_key TEXT NOT NULL,
    doc_id TEXT NOT NULL,
    at TEXT,
    kind TEXT NOT NULL,
    value TEXT,
    date_text TEXT,
    quote TEXT
);
CREATE INDEX IF NOT EXISTS idx_care_status_patient_at ON care_status (patient_key, kind, at);
CREATE TABLE IF NOT EXISTS followup_review (
    dedupe_key TEXT PRIMARY KEY,
    patient_key TEXT NOT NULL,
    reviewed_by TEXT,
    reviewed_at TEXT
);
CREATE TABLE IF NOT EXISTS summaries (
    patient_key TEXT NOT NULL,
    local_date TEXT NOT NULL,
    model TEXT NOT NULL,
    prompt_version TEXT NOT NULL,
    status TEXT NOT NULL,
    summary_json TEXT,
    through_note_at TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER,
    usd REAL,
    created_at TEXT NOT NULL,
    attempts INTEGER,
    since_at TEXT,
    drops_json TEXT,
    UNIQUE (patient_key, local_date)
);
CREATE TABLE IF NOT EXISTS run_notices (
    kind TEXT PRIMARY KEY,
    set_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS context_cache (
    kind TEXT PRIMARY KEY,
    fetched_at TEXT NOT NULL,
    status TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
"""

# Table ownership. Rebuilds clear and refill only their own group, plus the
# measurements rows for their source: RAW_DERIVED with source='api'
# (normalize.rebuild_normalized), FACT_DERIVED with source='note'
# (extract.facts.rebuild_fact_tables). Persistent, never cleared: raw_resources,
# sync_*, note_extractions, note_facts, followup_review, summaries
# (the daily AI summary rows; they hold guarded model output, same sensitivity as note_facts).
RAW_DERIVED = ("labs", "stay", "notes")
FACT_DERIVED = ("feeds", "brady_events", "visits", "note_events", "resp_support",
                "idfs_scores", "feeding_orders", "intakes", "brady_status", "oral_totals",
                "care_status")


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


def connect_readonly(data_dir: Path) -> sqlite3.Connection | None:
    """Open the existing database read-only (no schema work, nothing created); None when
    there is no database."""
    db_path = Path(data_dir) / "nicu.db"
    if not db_path.is_file():
        return None
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def _columns(conn, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _add_column(conn, table: str, column: str, decl: str) -> None:
    """ALTER TABLE ADD COLUMN unless present. Another process may add it between the
    check and the ALTER ("duplicate column name"): re-check and accept that."""
    if column in _columns(conn, table):
        return
    try:
        with conn:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
    except sqlite3.OperationalError:
        if column not in _columns(conn, table):
            raise


def _migrate(conn: sqlite3.Connection) -> None:
    _add_column(conn, "note_extractions", "max_tokens", "INTEGER")
    # note_facts: fixed-key guard drop counts per row (counts only), and the number of
    # calls made for this (doc_version, prompt_version, model); NULL on older rows = 1.
    _add_column(conn, "note_facts", "guard_json", "TEXT")
    _add_column(conn, "note_facts", "attempts", "INTEGER")
    # note_facts.raw_json: the model's parsed facts BEFORE the quote guard (ok rows only),
    # so `nicu reguard` can re-run a changed guard offline. Same sensitivity as
    # facts_json and notes.text: local only, never printed.
    _add_column(conn, "note_facts", "raw_json", "TEXT")
    # facts-v2 (task 14a): brady rows keep an explicit event date and whether the count
    # was stated. New fact tables come from SCHEMA (CREATE IF NOT EXISTS). feeds.idfs_text
    # from facts-v1 databases is left in place, unused (IDFS lives in idfs_scores).
    _add_column(conn, "brady_events", "event_date_text", "TEXT")
    _add_column(conn, "brady_events", "count_stated", "INTEGER")
    # facts-v4: current/past/standing events, and what a follow-up is about and when.
    _add_column(conn, "brady_events", "kind", "TEXT")
    _add_column(conn, "note_events", "due_text", "TEXT")
    _add_column(conn, "note_events", "topic", "TEXT")
    # summary-v3: where "what changed" starts, and the guard's drop counts.
    _add_column(conn, "summaries", "since_at", "TEXT")
    _add_column(conn, "summaries", "drops_json", "TEXT")
