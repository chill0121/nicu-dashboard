"""Raw FHIR resource storage with version history."""

import hashlib
import json
import re
import sqlite3
from datetime import datetime
from enum import StrEnum


class Change(StrEnum):
    NEW = "new"
    CHANGED = "changed"
    UNCHANGED = "unchanged"


# Sub-extensions Epic restamps on every read; ignored for change detection only.
VOLATILE_SUBEXTENSIONS = {
    (
        "http://hl7.org/fhir/us/core/StructureDefinition/us-core-medication-adherence",
        "dateAsserted",
    )
}


_BINARY_REF = re.compile(r"(?:^|/)Binary/([^/?#]+)$")


def binary_id(url: str) -> str | None:
    """The Binary id a note attachment URL points at, or None."""
    match = _BINARY_REF.search(url)
    return match.group(1) if match else None


def _strip_volatile(extensions: list) -> list:
    out = []
    for ext in extensions:
        if not isinstance(ext, dict):
            out.append(ext)
            continue
        subs = ext.get("extension")
        if isinstance(subs, list):
            kept = [
                s
                for s in subs
                if not (
                    isinstance(s, dict) and (ext.get("url"), s.get("url")) in VOLATILE_SUBEXTENSIONS
                )
            ]
            ext = {**ext, "extension": kept}
        out.append(ext)
    return out


def content_hash(resource: dict) -> str:
    body = {k: v for k, v in resource.items() if k != "meta"}
    if isinstance(body.get("extension"), list):  # copy; the stored JSON is untouched
        body["extension"] = _strip_volatile(body["extension"])
    text = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


_NEXT_SEQ = "(SELECT coalesce(max(seq), 0) + 1 FROM raw_resources)"
_KEY = "patient_key=? AND resource_type=? AND resource_id=?"


def upsert_raw(
    conn: sqlite3.Connection, patient_key: str, resource: dict, seen_at: datetime
) -> Change:
    """The current version of an id is the row with the greatest (last_seen, seq)."""
    rtype, rid = resource["resourceType"], resource["id"]
    vhash = content_hash(resource)
    ts = seen_at.isoformat()
    key = (patient_key, rtype, rid)
    with conn:
        current = conn.execute(
            f"SELECT version_hash FROM raw_resources WHERE {_KEY} "
            "ORDER BY last_seen DESC, seq DESC LIMIT 1",
            key,
        ).fetchone()
        if current is None:
            result = Change.NEW
        elif current["version_hash"] == vhash:
            result = Change.UNCHANGED
        else:
            result = Change.CHANGED
        touched = conn.execute(
            f"UPDATE raw_resources SET last_seen=?, seq={_NEXT_SEQ} "
            f"WHERE {_KEY} AND version_hash=?",
            (ts, *key, vhash),
        )
        if not touched.rowcount:
            conn.execute(
                f"INSERT INTO raw_resources VALUES (?,?,?,?,?,?,?,{_NEXT_SEQ})",
                (*key, vhash, json.dumps(resource), ts, ts),
            )
    return result


def latest_resources(
    conn: sqlite3.Connection, patient_key: str, resource_type: str
) -> list[dict]:
    rows = conn.execute(
        "SELECT json FROM (SELECT resource_id, json, ROW_NUMBER() OVER ("
        "PARTITION BY resource_id ORDER BY last_seen DESC, seq DESC) AS rn "
        "FROM raw_resources WHERE patient_key=? AND resource_type=?) "
        "WHERE rn=1 ORDER BY resource_id",
        (patient_key, resource_type),
    ).fetchall()
    return [json.loads(r["json"]) for r in rows]
