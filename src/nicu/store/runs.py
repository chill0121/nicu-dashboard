"""Sync run records."""

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Literal


@dataclass(frozen=True)
class PatientResult:
    status: Literal["ok", "auth_expired", "error"]
    new: int = 0
    changed: int = 0
    unchanged: int = 0
    unavailable: tuple[str, ...] = ()
    error: str | None = None


def start_run(conn: sqlite3.Connection, trigger: str, started_at: datetime) -> int:
    with conn:
        cur = conn.execute(
            "INSERT INTO sync_runs (trigger, started_at) VALUES (?, ?)",
            (trigger, started_at.isoformat()),
        )
    return cur.lastrowid


def record_patient_result(
    conn: sqlite3.Connection, run_id: int, patient_key: str, result: PatientResult
) -> None:
    with conn:
        conn.execute(
            "INSERT INTO sync_patient_results VALUES (?,?,?,?,?,?,?,?)",
            (
                run_id,
                patient_key,
                result.status,
                result.new,
                result.changed,
                result.unchanged,
                json.dumps(list(result.unavailable)),
                result.error,
            ),
        )


def finish_run(conn: sqlite3.Connection, run_id: int, finished_at: datetime) -> str:
    statuses = [
        r["status"]
        for r in conn.execute("SELECT status FROM sync_patient_results WHERE run_id=?", (run_id,))
    ]
    ok = statuses.count("ok")
    status = "failed" if ok == 0 else "ok" if ok == len(statuses) else "partial"
    with conn:
        conn.execute(
            "UPDATE sync_runs SET finished_at=?, status=? WHERE id=?",
            (finished_at.isoformat(), status, run_id),
        )
    return status
