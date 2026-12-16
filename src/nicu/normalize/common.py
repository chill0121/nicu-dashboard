"""Shared helpers for normalization: timestamps and raw-store lookups."""

import sqlite3
from datetime import UTC, datetime


def to_utc_iso(value) -> str | None:
    """ISO 8601 UTC string (seconds, trailing Z); naive input is taken as UTC."""
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, OverflowError):
        return None


def first_seen_map(conn: sqlite3.Connection, key: str, resource_type: str) -> dict[str, str]:
    """Earliest first_seen across all stored versions, per resource id."""
    rows = conn.execute(
        "SELECT resource_id, MIN(first_seen) AS fs FROM raw_resources "
        "WHERE patient_key=? AND resource_type=? GROUP BY resource_id",
        (key, resource_type),
    )
    return {r["resource_id"]: r["fs"] for r in rows}


def dicts(value) -> list[dict]:
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []
