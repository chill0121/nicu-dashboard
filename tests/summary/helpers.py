"""Synthetic rows for the summary tests (invented values only)."""

from datetime import UTC, datetime

from nicu.store.db import connect

TZ = "America/Los_Angeles"
NOW = datetime(2026, 12, 10, 20, 0, tzinfo=UTC)  # 12:00 local


def make_db(tmp_path):
    return connect(tmp_path)


def add_note(conn, key, doc_id, written_at, text, *, code="2080N0001X",
             label="Neonatal-Perinatal Medicine", type_label="Progress Notes", role=None):
    conn.execute(
        "INSERT INTO notes (patient_key, doc_id, doc_version, written_at, type_label,"
        " api_role_code, api_role_label, status, text, text_hash)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)",
        (key, doc_id, "1", written_at, type_label, code, label, "ok", text, f"h-{doc_id}"),
    )
    if role:
        conn.execute("INSERT INTO visits (patient_key, doc_id, at, role) VALUES (?,?,?,?)",
                     (key, doc_id, written_at, role))
    conn.commit()


def add_weight(conn, key, at, value):
    conn.execute("INSERT INTO measurements (patient_key, kind, value, unit, at, source)"
                 " VALUES (?,?,?,?,?,?)", (key, "weight_g", value, "g", at, "api"))
    conn.commit()
