"""Most recent note per author role ("last seen by")."""

import sqlite3
from datetime import UTC, datetime

IGNORED_ROLES = ("other", "unknown")
NAIVE_NOW = "now must be timezone-aware"
NAIVE_NOTE_TIME = "note time must be timezone-aware"


def aware_utc(dt: datetime, message: str) -> datetime:
    """`dt` in UTC; raises ValueError(message) if it has no offset."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError(message)
    return dt.astimezone(UTC)


def note_instant(ts_iso: str) -> datetime:
    """A stored note time as a UTC datetime; naive values raise ValueError."""
    return aware_utc(datetime.fromisoformat(ts_iso), NAIVE_NOTE_TIME)


def last_seen(conn: sqlite3.Connection, key: str, now: datetime) -> dict[str, datetime]:
    """Most recent visits.at per role, as UTC datetimes.

    Skips roles 'other' and 'unknown', rows without a time, and notes after `now`.
    Times are compared as instants (stored offsets may differ), not as text.
    A naive `now` or a naive stored time raises ValueError.
    """
    now = aware_utc(now, NAIVE_NOW)
    out: dict[str, datetime] = {}
    rows = conn.execute(
        "SELECT role, at FROM visits WHERE patient_key=? AND at IS NOT NULL AND role IS NOT NULL",
        (key,),
    )
    for role, at in rows:
        if role in IGNORED_ROLES:
            continue
        ts = note_instant(at)
        if ts > now:
            continue
        if role not in out or ts > out[role]:
            out[role] = ts
    return out
