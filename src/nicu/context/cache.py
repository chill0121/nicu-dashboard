"""context_cache access. One row per kind; claim() lets exactly one caller fetch."""

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

KINDS = ("drive_out", "drive_back", "weather", "nws_point")


@dataclass(frozen=True)
class CacheRow:
    kind: str
    fetched_at: datetime
    status: str
    payload: dict


def _ts(when: datetime) -> str:
    return when.astimezone(UTC).isoformat(timespec="seconds")


def get(conn: sqlite3.Connection, kind: str) -> CacheRow | None:
    row = conn.execute(
        "SELECT kind, fetched_at, status, payload_json FROM context_cache WHERE kind = ?",
        (kind,),
    ).fetchone()
    if row is None:
        return None
    try:
        payload = json.loads(row[3])
    except ValueError:
        payload = {}
    return CacheRow(row[0], datetime.fromisoformat(row[1]), row[2], payload)


def claim(conn: sqlite3.Connection, kind: str, now: datetime, max_age_s: float) -> bool:
    """True for exactly one caller when the row is missing or at least max_age_s old.

    A single INSERT OR IGNORE / UPDATE ... WHERE statement decides, so SQLite's write
    lock serialises concurrent callers (threads or processes).
    """
    stamp = _ts(now)
    with conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO context_cache (kind, fetched_at, status, payload_json) "
            "VALUES (?, ?, 'pending', '{}')",
            (kind, stamp),
        )
        if cur.rowcount == 1:
            return True
        cutoff = _ts(now - timedelta(seconds=max_age_s))
        cur = conn.execute(
            "UPDATE context_cache SET fetched_at = ? WHERE kind = ? AND fetched_at <= ?",
            (stamp, kind, cutoff),
        )
        return cur.rowcount == 1


def put(
    conn: sqlite3.Connection, kind: str, now: datetime, status: str, payload: dict | None
) -> None:
    """Store a result. payload=None keeps the previous payload (error path)."""
    stamp = _ts(now)
    with conn:
        if payload is None:
            cur = conn.execute(
                "UPDATE context_cache SET fetched_at = ?, status = ? WHERE kind = ?",
                (stamp, status, kind),
            )
            if cur.rowcount:
                return
            payload = {}
        conn.execute(
            "INSERT INTO context_cache (kind, fetched_at, status, payload_json) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(kind) DO UPDATE SET "
            "fetched_at = excluded.fetched_at, status = excluded.status, "
            "payload_json = excluded.payload_json",
            (kind, stamp, status, json.dumps(payload, sort_keys=True)),
        )


def delete(conn: sqlite3.Connection, kind: str) -> None:
    with conn:
        conn.execute("DELETE FROM context_cache WHERE kind = ?", (kind,))
