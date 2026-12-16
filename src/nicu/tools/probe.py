"""Counts-only status report. Output contains patient keys and numbers, never content.

Release lag definition: a note counts when its earliest first_seen (across versions)
is later than the finished_at of the patient's first successful run (earliest
sync_runs id with an "ok" result for that patient); the first successful run is
the initial backfill. lag = first_seen - DocumentReference.date, in hours.
Notes with a missing or unparseable date are skipped for age and lag.

That lag includes the time between syncs, so two figures are reported: the
upper bound above, and a lower bound per counted note,
max(0, finished_at of the previous finished ok run before first_seen - date).
median_sync_interval_hours is the median gap between consecutive finished ok runs.
"""

import itertools
import json
import re
import sqlite3
import statistics
from collections import Counter
from datetime import UTC, datetime, timedelta

from nicu.config import Config
from nicu.secrets import TokenStore
from nicu.store.raw import latest_resources
from nicu.tools.shape import sanitize_content_type

_LABEL_MAX = 60
_NUCC = "urn:oid:2.16.840.1.113883.6.101"
_EXT_CAT = "urn:oid:1.2.840.114350.1.72.1.7.7.10.696784.72072"
_LOINC = "http://loinc.org"
_SAFE_LABEL = re.compile(r"[A-Za-z0-9 ,/&()\-.]+")
_KEY_VITALS = {
    "29463-7": "weight",
    "3141-9": "weight",
    "9843-4": "head circumference",
    "8302-2": "length/height",
    "8306-3": "length/height",
    "8310-5": "temperature",
    "8867-4": "heart rate",
    "9279-1": "resp rate",
    "2708-6": "spo2",
    "59408-5": "spo2",
    "85354-9": "blood pressure",
}


def sanitize_label(value) -> str:
    """ASCII letters, digits, space and ,/&()-. only, max 60 chars; else "(redacted)"."""
    if not isinstance(value, str) or not value:
        return "(none)"
    if len(value) > _LABEL_MAX or not _SAFE_LABEL.fullmatch(value):
        return "(redacted)"
    return value


def _code_label(code, display, pattern: str) -> str:
    ok = isinstance(code, str) and re.fullmatch(pattern, code, re.ASCII)
    return f"{code} {sanitize_label(display)}" if ok else "(invalid)"


def _codings(cc) -> list[dict]:
    codings = cc.get("coding") if isinstance(cc, dict) else None
    return [c for c in codings or [] if isinstance(c, dict)]


def _sorted(counter: Counter) -> dict:
    return dict(sorted(counter.items(), key=lambda kv: (-kv[1], kv[0])))


def _items(value) -> list[dict]:
    return [x for x in value or [] if isinstance(x, dict)] if isinstance(value, list) else []


def _note_roles(note: dict) -> set[str]:
    roles = set()
    context = note.get("context")
    for ext in _items(context.get("extension") if isinstance(context, dict) else None):
        for c in _codings(ext.get("valueCodeableConcept")):
            if c.get("system") == _NUCC:
                roles.add(_code_label(c.get("code"), c.get("display"), r"[0-9A-Z]{10}"))
    return roles


def _note_ext_cats(note: dict) -> set[str]:
    cats = set()
    for ext in _items(note.get("extension")):
        for inner in _items(ext.get("extension")):
            for c in _codings(inner.get("valueCodeableConcept")):
                if c.get("system") == _EXT_CAT:
                    cats.add(_code_label(c.get("code"), c.get("display"), r"[A-Za-z0-9._-]{1,32}"))
    return cats


def _parse(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


_BUCKETS = (("<1d", 24), ("1-3d", 72), ("3-7d", 168), ("7-14d", 336), ("14-30d", 720), (">30d", None))
_DAY_KEYS = ("none", "1", "2-3", "4+")


def _bucket(age_hours: float) -> str:
    for name, upper in _BUCKETS:
        if upper is None or age_hours < upper:
            return name
    return _BUCKETS[-1][0]  # pragma: no cover


def _age_info(typed_dates: list[tuple[str, datetime]], now: datetime) -> tuple[dict, int | None, dict]:
    """Buckets per type, span in whole days, and per-UTC-day note-count distribution (no dates)."""
    usable = []
    for label, dt in typed_dates:
        try:
            usable.append((label, dt, dt.astimezone(UTC).date()))
        except (OverflowError, ValueError):  # outside the supported range: treat as unparseable
            continue
    typed_dates = [(label, dt) for label, dt, _ in usable]
    per_type: dict[str, Counter] = {}
    for label, dt in typed_dates:
        per_type.setdefault(label, Counter())[_bucket((now - dt).total_seconds() / 3600)] += 1
    buckets = {
        label: {name: c[name] for name, _ in _BUCKETS if c[name]}
        for label, c in sorted(per_type.items())
    }
    dist = dict.fromkeys(_DAY_KEYS, 0)
    if not typed_dates:
        return buckets, None, dist
    stamps = [dt for _, dt in typed_dates]
    span = (max(stamps) - min(stamps)).days
    per_day = Counter(day for _, _, day in usable)
    first = min(per_day)
    for offset in range((max(per_day) - first).days + 1):
        n = per_day.get(first + timedelta(days=offset), 0)
        dist["none" if n == 0 else "1" if n == 1 else "2-3" if n <= 3 else "4+"] += 1
    return buckets, span, dist


def _label(value) -> str:
    return value[:_LABEL_MAX] if isinstance(value, str) and value else "(none)"


def _first_success_end(conn, key: str) -> datetime | None:
    row = conn.execute(
        "SELECT r.finished_at FROM sync_runs r "
        "JOIN sync_patient_results p ON p.run_id = r.id "
        "WHERE p.patient_key=? AND p.status='ok' AND r.finished_at IS NOT NULL ORDER BY r.id LIMIT 1",
        (key,),
    ).fetchone()
    if row is None:
        return None
    # An unfinished run never qualifies (its end time is unknown); the next finished ok run does.
    return _parse(row["finished_at"])


def _success_ends(conn, key: str) -> list[datetime]:
    rows = conn.execute(
        "SELECT r.finished_at FROM sync_runs r "
        "JOIN sync_patient_results p ON p.run_id = r.id "
        "WHERE p.patient_key=? AND p.status='ok' AND r.finished_at IS NOT NULL ORDER BY r.id",
        (key,),
    ).fetchall()
    return sorted(d for d in (_parse(r["finished_at"]) for r in rows) if d is not None)


def _lags(
    conn, key: str, dates: dict[str, datetime], ends: list[datetime]
) -> tuple[list[float], list[float]]:
    """(upper, lower) lags in hours for notes first seen after the backfill."""
    cutoff = _first_success_end(conn, key)
    if cutoff is None:
        return [], []
    rows = conn.execute(
        "SELECT resource_id, MIN(first_seen) AS fs FROM raw_resources "
        "WHERE patient_key=? AND resource_type='DocumentReference' GROUP BY resource_id",
        (key,),
    ).fetchall()
    upper, lower = [], []
    for r in rows:
        seen, dated = _parse(r["fs"]), dates.get(r["resource_id"])
        if seen is not None and dated is not None and seen > cutoff:
            upper.append((seen - dated).total_seconds() / 3600)
            prev = max((e for e in ends if e < seen), default=cutoff)
            lower.append(max(0.0, (prev - dated).total_seconds() / 3600))
    return upper, lower


def _token_info(store: TokenStore, key: str, now: datetime) -> dict:
    t = store.load(key)
    if t is None:
        return {
            "present": False,
            "has_refresh_token": False,
            "access_expires_in_min": 0,
            "token_lifetimes_at_issue_days": {},
        }
    return {
        "present": True,
        "has_refresh_token": bool(t.refresh_token),
        "access_expires_in_min": int((t.expires_at - now).total_seconds() // 60),
        "token_lifetimes_at_issue_days": {k: int(v // 86400) for k, v in t.extra_expiry.items()},
    }


def build_probe(conn: sqlite3.Connection, store: TokenStore, cfg: Config, now: datetime) -> dict:
    last = conn.execute("SELECT max(id) AS id FROM sync_runs").fetchone()["id"]
    report: dict[str, dict] = {}
    for p in cfg.patients:
        counts = {
            r["resource_type"]: r["n"]
            for r in conn.execute(
                "SELECT resource_type, COUNT(DISTINCT resource_id) AS n FROM raw_resources "
                "WHERE patient_key=? GROUP BY resource_type ORDER BY resource_type",
                (p.key,),
            )
        }
        unavailable: list[str] = []
        if last is not None:
            row = conn.execute(
                "SELECT unavailable_json FROM sync_patient_results "
                "WHERE run_id=? AND patient_key=?",
                (last, p.key),
            ).fetchone()
            if row:
                unavailable = json.loads(row["unavailable_json"])
        notes = latest_resources(conn, p.key, "DocumentReference")
        types: Counter = Counter()
        ctypes: Counter = Counter()
        dates: dict[str, datetime] = {}
        typed_dates: list[tuple[str, datetime]] = []
        roles: Counter = Counter()
        ext_cats: Counter = Counter()
        author_refs: set = set()
        author_types: Counter = Counter()
        with_author = 0
        for n in notes:
            coding = ((n.get("type") or {}).get("coding") or [{}])[0]
            raw_label = coding.get("display") if isinstance(coding, dict) else None
            types[_label(raw_label)] += 1
            type_label = sanitize_label(raw_label)
            for role in _note_roles(n) or {"(no role)"}:
                roles[f"{type_label} | {role}"] += 1
            ext_cats.update(_note_ext_cats(n))
            authors = _items(n.get("author"))
            if authors:
                with_author += 1
            for a in authors:
                if isinstance(a.get("reference"), str):
                    author_refs.add(a["reference"])
                author_types[sanitize_label(a.get("type"))] += 1
            for c in n.get("content") or []:
                att = c.get("attachment") if isinstance(c, dict) else None
                if isinstance(att, dict):
                    ctypes[sanitize_content_type(att.get("contentType"))] += 1
            dated = _parse(n.get("date"))
            if dated is not None:
                dates[n["id"]] = dated
                typed_dates.append((type_label, dated))
        newest = None
        if dates:
            newest = round((now - max(dates.values())).total_seconds() / 3600, 1)
        obs_cats: Counter = Counter()
        vitals: Counter = Counter()
        for o in latest_resources(conn, p.key, "Observation"):
            codes = [
                c.get("code")
                for cat in _items(o.get("category"))
                for c in _codings(cat)
            ]
            for code in codes or [None]:
                ok = isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,32}", code, re.ASCII)
                obs_cats[code if ok else "(invalid)" if code is not None else "(none)"] += 1
            labels = {
                _KEY_VITALS[c["code"]]
                for c in _codings(o.get("code"))
                if c.get("system") == _LOINC
                and isinstance(c.get("code"), str)
                and c["code"] in _KEY_VITALS
            }
            vitals.update(labels)
        age_buckets, span_days, per_day = _age_info(typed_dates, now)
        ends = _success_ends(conn, p.key)
        upper, lower = _lags(conn, p.key, dates, ends)
        gaps = [(b - a).total_seconds() / 3600 for a, b in itertools.pairwise(ends)]
        report[p.key] = {
            "counts": counts,
            "unavailable": unavailable,
            "note_types": dict(types),
            "note_content_types": dict(ctypes),
            "note_roles": _sorted(roles),
            "note_ext_categories": _sorted(ext_cats),
            "author_counts": {
                "notes_with_author": with_author,
                "distinct_authors": len(author_refs),
                "author_types": _sorted(author_types),
            },
            "observation_categories": _sorted(obs_cats),
            "key_vitals": _sorted(vitals),
            "newest_note_age_hours": newest,
            "note_age_buckets": age_buckets,
            "note_span_days": span_days,
            "notes_per_day_distribution": per_day,
            "median_note_release_lag_hours_upper": round(statistics.median(upper), 1) if upper else None,
            "median_note_release_lag_hours_lower": round(statistics.median(lower), 1) if lower else None,
            "median_sync_interval_hours": round(statistics.median(gaps), 1) if gaps else None,
            "token": _token_info(store, p.key, now),
        }
    return report


def _kv(d: dict) -> str:
    return ", ".join(f"{k}={v}" for k, v in d.items()) or "none"


def format_probe(report: dict) -> str:
    lines = []
    for key, r in report.items():
        t = r["token"]
        lines.append(f"{key}:")
        lines.append("  counts: " + (", ".join(f"{k}={v}" for k, v in r["counts"].items()) or "none"))
        lines.append("  unavailable: " + (", ".join(r["unavailable"]) or "none"))
        lines.append("  note types: " + (", ".join(f"{k}={v}" for k, v in r["note_types"].items()) or "none"))
        lines.append(
            "  note content types: "
            + (", ".join(f"{k}={v}" for k, v in r["note_content_types"].items()) or "none")
        )
        lines.append("  note roles: " + _kv(r["note_roles"]))
        lines.append("  note ext categories: " + _kv(r["note_ext_categories"]))
        ac = r["author_counts"]
        lines.append(
            f"  author counts: notes_with_author={ac['notes_with_author']} "
            f"distinct_authors={ac['distinct_authors']} types: {_kv(ac['author_types'])}"
        )
        lines.append("  observation categories: " + _kv(r["observation_categories"]))
        lines.append("  key vitals: " + _kv(r["key_vitals"]))
        lines.append(f"  newest note age (h): {r['newest_note_age_hours']}")
        for label, b in r["note_age_buckets"].items():
            lines.append(f"  note age {label}: {_kv(b)}")
        lines.append(f"  note span (days): {r['note_span_days']}")
        lines.append("  note days: " + _kv(r["notes_per_day_distribution"]))
        lines.append(f"  median release lag upper (h): {r['median_note_release_lag_hours_upper']}")
        lines.append(f"  median release lag lower (h): {r['median_note_release_lag_hours_lower']}")
        lines.append(f"  median sync interval (h): {r['median_sync_interval_hours']}")
        lines.append(
            f"  token: present={t['present']} refresh={t['has_refresh_token']} "
            f"access_expires_in_min={t['access_expires_in_min']} "
            f"token_lifetimes_at_issue_days={t['token_lifetimes_at_issue_days']}"
        )
    return "\n".join(lines)
