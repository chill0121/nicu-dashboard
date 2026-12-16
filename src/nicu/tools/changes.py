"""Paths-only change report. Output contains patient keys, resource types, JSON paths
and counts, never values.

For each resource whose latest stored version differs from the previous one, the two
JSON documents are compared and the paths of differing leaves (added, removed or
changed) are counted. Dict keys are joined by "."; list indices become "[]". Objects
inside extension / modifierExtension lists carry their url only when it is a plain
http(s)/urn:oid URL. The meta subtree is ignored.
"""

import json
import re
import sqlite3
from collections import Counter

from nicu.config import Config
from nicu.tools.probe import _sorted, sanitize_label

_MAX_PATHS = 25
_SEGMENT = re.compile(r"[A-Za-z0-9_]{1,40}", re.ASCII)
_SAFE_URL = re.compile(r"(https?://|urn:oid:)[A-Za-z0-9._/:#-]{1,200}", re.ASCII)
_EXTENSIONS = {"extension", "modifierExtension"}
_MISSING = object()


def _segment(key) -> str:
    return key if isinstance(key, str) and _SEGMENT.fullmatch(key) else "(odd)"


def _element_suffix(name: str, old, new) -> str:
    if name not in _EXTENSIONS:
        return "[]"
    for side in (new, old):
        if isinstance(side, dict):
            url = side.get("url")
            if isinstance(url, str) and _SAFE_URL.fullmatch(url):
                return f"[url={url}]"
            break
    return "[]"


def _join(prefix: str, seg: str) -> str:
    return f"{prefix}.{seg}" if prefix else seg


def _diff(old, new, path: str, name: str, out: set[str]) -> None:
    if isinstance(old, dict) and isinstance(new, dict):
        for key in old.keys() | new.keys():
            if not path and key == "meta":
                continue
            _diff(old.get(key, _MISSING), new.get(key, _MISSING), _join(path, _segment(key)), key, out)
    elif isinstance(old, list) and isinstance(new, list):
        for i in range(max(len(old), len(new))):
            a = old[i] if i < len(old) else _MISSING
            b = new[i] if i < len(new) else _MISSING
            _diff(a, b, path + _element_suffix(name, a, b), "", out)
    elif old is _MISSING or new is _MISSING or isinstance(old, dict | list) != isinstance(new, dict | list):
        # Added, removed or changed container shape: report the leaves of whatever is present.
        for side in (old, new):
            if side is _MISSING:
                continue
            if isinstance(side, dict | list):
                _leaves(side, path, name, out)
            else:
                out.add(path)
    elif old != new or type(old) is not type(new):
        out.add(path)


def _leaves(value, path: str, name: str, out: set[str]) -> None:
    if isinstance(value, dict):
        for key, v in value.items():
            _leaves(v, _join(path, _segment(key)), key, out)
    elif isinstance(value, list):
        for i, v in enumerate(value):
            _leaves(v, path + _element_suffix(name, _MISSING, v), "", out)
    else:
        out.add(path)


def changed_paths(old: dict, new: dict) -> set[str]:
    out: set[str] = set()
    _diff(old, new, "", "", out)
    return out


def _latest_two(conn: sqlite3.Connection, key: str):
    return conn.execute(
        "SELECT resource_type, resource_id, rn, json FROM ("
        "SELECT resource_type, resource_id, json, ROW_NUMBER() OVER ("
        "PARTITION BY resource_type, resource_id ORDER BY last_seen DESC, seq DESC) AS rn "
        "FROM raw_resources WHERE patient_key=?) WHERE rn<=2 "
        "ORDER BY resource_type, resource_id, rn",
        (key,),
    ).fetchall()


def build_changes(conn: sqlite3.Connection, cfg: Config) -> dict:
    report: dict[str, dict] = {}
    for p in cfg.patients:
        versions: dict[tuple[str, str], dict[int, str]] = {}
        for r in _latest_two(conn, p.key):
            versions.setdefault((r["resource_type"], r["resource_id"]), {})[r["rn"]] = r["json"]
        changed: Counter = Counter()
        paths: dict[str, Counter] = {}
        for (raw_type, _), v in versions.items():
            if 2 not in v:
                continue
            rtype = sanitize_label(raw_type)
            changed[rtype] += 1
            paths.setdefault(rtype, Counter()).update(
                changed_paths(json.loads(v[2]), json.loads(v[1]))
            )
        per_type = {}
        for rtype in sorted(changed):
            ordered = _sorted(paths[rtype])
            entry = {"resources_changed": changed[rtype], "paths": dict(list(ordered.items())[:_MAX_PATHS])}
            if len(ordered) > _MAX_PATHS:
                entry["truncated"] = True
            per_type[rtype] = entry
        report[p.key] = per_type
    return report


def format_changes(report: dict) -> str:
    lines = []
    for key, types in report.items():
        lines.append(f"{key}:")
        for rtype, entry in types.items():
            lines.append(f"  {rtype}: {entry['resources_changed']} resources changed")
            lines.extend(f"    {path}: {n}" for path, n in entry["paths"].items())
            if entry.get("truncated"):
                lines.append("    (truncated)")
    return "\n".join(lines)
