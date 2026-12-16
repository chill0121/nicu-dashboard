"""Rebuild the normalized tables from the raw FHIR store."""

import sqlite3

from nicu.normalize.notes import notes_from_raw
from nicu.normalize.observations import collect
from nicu.normalize.stay import stay_from_raw
from nicu.store.db import RAW_DERIVED


def _insert(conn: sqlite3.Connection, table: str, key: str, rows: list[dict]) -> None:
    for row in rows:
        cols = ["patient_key", *row]
        conn.execute(
            f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
            [key, *row.values()],
        )


def rebuild_normalized(conn: sqlite3.Connection, patient_key: str) -> dict[str, int]:
    """Clear and refill this patient's RAW_DERIVED tables and source='api' measurements.

    One transaction. FACT_DERIVED tables, note_facts, followup_review and
    source='note' measurements are never touched. Row counts per table are
    returned, plus dropped_weights (implausible weights) and skipped_unit (unconvertible units).
    """
    measurements, labs, dropped, skipped = collect(conn, patient_key)
    stay = stay_from_raw(conn, patient_key)
    notes = notes_from_raw(conn, patient_key)
    with conn:
        for table in RAW_DERIVED:
            conn.execute(f"DELETE FROM {table} WHERE patient_key=?", (patient_key,))
        conn.execute("DELETE FROM measurements WHERE patient_key=? AND source='api'", (patient_key,))
        _insert(conn, "measurements", patient_key, measurements)
        _insert(conn, "labs", patient_key, labs)
        _insert(conn, "stay", patient_key, [stay] if stay else [])
        _insert(conn, "notes", patient_key, notes)
    return {
        "measurements": len(measurements),
        "labs": len(labs),
        "stay": 1 if stay else 0,
        "notes": len(notes),
        "dropped_weights": dropped,
        "skipped_unit": skipped,
    }
