"""Latest feeding from note facts. None on any field means "not stated"."""

import sqlite3
from dataclasses import dataclass


@dataclass(frozen=True)
class Feeding:
    volume_ml: float | None
    duration_min: float | None
    route: str | None
    milk: str | None
    idfs_text: str | None
    at: str
    doc_id: str
    source: str = "note"


def latest_feeding(conn: sqlite3.Connection, key: str) -> Feeding | None:
    """Latest feed by `at`; ties go to the greatest doc_id (deterministic)."""
    r = conn.execute(
        "SELECT volume_ml, duration_min, route, milk, idfs_text, at, doc_id FROM feeds "
        "WHERE patient_key=? AND at IS NOT NULL ORDER BY at DESC, doc_id DESC LIMIT 1",
        (key,),
    ).fetchone()
    if r is None:
        return None
    return Feeding(**dict(r))
