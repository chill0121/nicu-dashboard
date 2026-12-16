"""Encounter period to the NICU stay."""

import sqlite3

from nicu.normalize.common import to_utc_iso
from nicu.store.raw import latest_resources


def stay_from_raw(conn: sqlite3.Connection, key: str) -> dict | None:
    """Earliest Encounter start; discharge only when every dated Encounter has ended."""
    starts, ends, open_ended = [], [], False
    for enc in latest_resources(conn, key, "Encounter"):
        period = enc.get("period") if isinstance(enc.get("period"), dict) else {}
        start = to_utc_iso(period.get("start"))
        if start is None:
            continue
        starts.append(start)
        end = to_utc_iso(period.get("end"))
        if end is None:
            open_ended = True
        else:
            ends.append(end)
    if not starts:
        return None
    return {
        "admitted_at": min(starts),
        "discharged_at": max(ends) if ends and not open_ended else None,
    }
