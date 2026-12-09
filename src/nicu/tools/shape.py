"""Redacted structure dump of stored FHIR resources.

The output is meant to be shared, so the rule is: keep structure, drop content.
Only string values under KEEP_VALUE_KEYS survive (resource types, code systems,
codes, content types). `code` strings survive only under CODE_KEEP_PATHS
(lab/document/encounter vocabularies); elsewhere (diagnoses, medications,
procedures) they become "<code>". Every other scalar becomes a type placeholder. Dict keys
are kept only when they look like schema field names.
"""

import re
import sqlite3

from nicu.config import Config
from nicu.store.raw import latest_resources

KEEP_VALUE_KEYS = {"resourceType", "system", "code", "contentType"}
_FIELD_NAME = re.compile(r"_?[a-z][A-Za-z0-9]{0,63}", re.ASCII)
_RESOURCE_TYPE = re.compile(r"[A-Z][A-Za-z]{1,63}", re.ASCII)
_MEDIA_TYPE = re.compile(r"[\w.+-]+/[\w.+-]+", re.ASCII)
_SYSTEM = re.compile(r"[a-z][a-z0-9+.-]*:[\x21-\x7e]+", re.ASCII)
_CODE = re.compile(r"[\w.:/|+-]{1,64}", re.ASCII)
_DATE_SHAPED = re.compile(r"\d{4}-\d{2}-\d{2}.*", re.DOTALL)

# (resourceType, top-level field) prefixes under which `code` strings are kept.
CODE_KEEP_PATHS = {
    ("Observation", "code"),
    ("Observation", "category"),
    ("Observation", "interpretation"),
    ("Observation", "valueQuantity"),
    ("Observation", "referenceRange"),
    ("DiagnosticReport", "code"),
    ("DiagnosticReport", "category"),
    ("DocumentReference", "type"),
    ("DocumentReference", "category"),
    ("Encounter", "class"),
    ("Encounter", "type"),
}


def sanitize_content_type(value) -> str:
    """Media type only: parameters (e.g. name=...) are dropped; malformed -> "<str>"."""
    if not isinstance(value, str):
        return "<str>"
    base = value.split(";", 1)[0].strip().lower()
    return base if _MEDIA_TYPE.fullmatch(base) else "<str>"


def sanitize_kept(key: str, value: str) -> str:
    """Format-check a string kept because of its key; anything odd becomes "<str>"."""
    if key == "contentType":
        return sanitize_content_type(value)
    if key == "code" and _DATE_SHAPED.fullmatch(value):
        return "<str>"
    pattern = {"system": _SYSTEM, "code": _CODE, "resourceType": _RESOURCE_TYPE}[key]
    return value if pattern.fullmatch(value) else "<str>"


def _scalar(value, key: str | None, path: tuple = ()) -> str:
    if isinstance(value, bool):
        return "<bool>"
    if isinstance(value, (int, float)):
        return "<number>"
    if value is None:
        return "<null>"
    if isinstance(value, str):
        if key not in KEEP_VALUE_KEYS:
            return "<str>"
        if key == "code" and tuple(path[:2]) not in CODE_KEEP_PATHS:
            return "<code>"
        return sanitize_kept(key, value)
    return "<str>"


def _safe_key(key) -> str:
    return key if isinstance(key, str) and _FIELD_NAME.fullmatch(key) else "<key>"


def shape_of(value, key: str | None = None, path: tuple = ()):
    # `key` is only ever the direct dict key of a scalar; lists and dicts reset it.
    # `path` is (resourceType, field, subfield, ...); lists do not add a step.
    if isinstance(value, dict):
        out: dict = {}
        if not path and isinstance(value.get("resourceType"), str):
            path = (value["resourceType"],)
        for k, v in value.items():
            sk = _safe_key(k)
            shaped = shape_of(v, sk, path + (sk,) if path else ())
            out[sk] = merge_shapes(out[sk], shaped) if sk in out else shaped
        return out
    if isinstance(value, list):
        merged = None
        for i, item in enumerate(value):
            shaped = shape_of(item, None, path)
            merged = shaped if i == 0 else merge_shapes(merged, shaped)
        return [] if merged is None else [merged]
    return _scalar(value, key, path)


def merge_shapes(a, b):
    if isinstance(a, dict) and isinstance(b, dict):
        out = dict(a)
        for k, v in b.items():
            out[k] = merge_shapes(out[k], v) if k in out else v
        return out
    if isinstance(a, list) and isinstance(b, list):
        if not a:
            return b
        if not b:
            return a
        return [merge_shapes(a[0], b[0])]
    if isinstance(a, str) and isinstance(b, str):
        if a == b:
            return a
        return "|".join(sorted(set(a.split("|")) | set(b.split("|"))))
    if a == b:
        return a
    return {"<variants>": [a, b]}


def _reduce(rtype: str, resource: dict) -> dict:
    if rtype == "Binary":
        resource = {k: resource.get(k) for k in ("resourceType", "contentType", "data") if k in resource}
    return resource


def shape_dump(conn: sqlite3.Connection, cfg: Config) -> dict[str, object]:
    """resource_type -> merged shape over the current version of every resource."""
    out: dict[str, object] = {}
    for p in cfg.patients:
        rows = conn.execute(
            "SELECT resource_type FROM raw_resources WHERE patient_key=? "
            "GROUP BY resource_type",
            (p.key,),
        ).fetchall()
        for row in rows:
            rtype = row["resource_type"]
            for res in latest_resources(conn, p.key, rtype):
                shaped = shape_of(_reduce(rtype, res))
                label = rtype if _RESOURCE_TYPE.fullmatch(rtype) else "<key>"
                out[label] = merge_shapes(out[label], shaped) if label in out else shaped
    return out
