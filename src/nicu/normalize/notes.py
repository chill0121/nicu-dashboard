"""DocumentReference + Binary to notes."""

import base64
import binascii
import hashlib
import sqlite3

from nicu.ai.text import html_to_text
from nicu.normalize.common import dicts, first_seen_map, to_utc_iso
from nicu.store.raw import binary_id, content_hash, latest_resources
from nicu.tools.probe import _NUCC


def _role(docref: dict) -> tuple[str | None, str | None]:
    context = docref.get("context")
    for ext in dicts(context.get("extension") if isinstance(context, dict) else None):
        concept = ext.get("valueCodeableConcept")
        for c in dicts(concept.get("coding") if isinstance(concept, dict) else None):
            code = c.get("code")
            if c.get("system") == _NUCC and isinstance(code, str) and len(code) == 10:
                display = c.get("display")
                return code, display if isinstance(display, str) else None
    return None, None


def _type_label(docref: dict) -> str | None:
    t = docref.get("type")
    if not isinstance(t, dict):
        return None
    for c in dicts(t.get("coding")):
        if isinstance(c.get("display"), str):
            return c["display"]
    return t.get("text") if isinstance(t.get("text"), str) else None


def _html_binary_ids(docref: dict) -> list[str]:
    ids = []
    for content in dicts(docref.get("content")):
        att = content.get("attachment")
        if not isinstance(att, dict):
            continue
        ctype = str(att.get("contentType") or "").split(";")[0].strip().lower()
        bid = binary_id(att["url"]) if isinstance(att.get("url"), str) else None
        if ctype == "text/html" and bid:
            ids.append(bid)
    return ids


def _decode(binary: dict) -> str | None:
    data = binary.get("data")
    if not isinstance(data, str):
        return None
    try:
        return base64.b64decode(data, validate=False).decode("utf-8", errors="replace")
    except (binascii.Error, ValueError):
        return None


def notes_from_raw(conn: sqlite3.Connection, key: str) -> list[dict]:
    binaries = {b["id"]: b for b in latest_resources(conn, key, "Binary") if "id" in b}
    seen = first_seen_map(conn, key, "DocumentReference")
    notes = []
    for d in latest_resources(conn, key, "DocumentReference"):
        html = next(
            (h for bid in _html_binary_ids(d) if bid in binaries and (h := _decode(binaries[bid])) is not None),
            None,
        )
        text = html_to_text(html) if html is not None else ""
        code, label = _role(d)
        notes.append(
            {
                "doc_id": d["id"],
                "doc_version": content_hash(d),
                "written_at": to_utc_iso(d.get("date")),
                "type_label": _type_label(d),
                "api_role_code": code,
                "api_role_label": label,
                "status": "ok" if html is not None else "no_content",
                "text": text,
                "text_hash": hashlib.sha256(text.encode()).hexdigest(),
                "first_seen": seen.get(d["id"]),
            }
        )
    return notes
