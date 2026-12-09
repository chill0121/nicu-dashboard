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
import sqlite3
import statistics
from collections import Counter
from datetime import UTC, datetime

from nicu.config import Config
from nicu.secrets import TokenStore
from nicu.store.raw import latest_resources
from nicu.tools.shape import sanitize_content_type

_LABEL_MAX = 60


def _parse(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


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
        for n in notes:
            coding = ((n.get("type") or {}).get("coding") or [{}])[0]
            types[_label(coding.get("display") if isinstance(coding, dict) else None)] += 1
            for c in n.get("content") or []:
                att = c.get("attachment") if isinstance(c, dict) else None
                if isinstance(att, dict):
                    ctypes[sanitize_content_type(att.get("contentType"))] += 1
            dated = _parse(n.get("date"))
            if dated is not None:
                dates[n["id"]] = dated
        newest = None
        if dates:
            newest = round((now - max(dates.values())).total_seconds() / 3600, 1)
        ends = _success_ends(conn, p.key)
        upper, lower = _lags(conn, p.key, dates, ends)
        gaps = [(b - a).total_seconds() / 3600 for a, b in itertools.pairwise(ends)]
        report[p.key] = {
            "counts": counts,
            "unavailable": unavailable,
            "note_types": dict(types),
            "note_content_types": dict(ctypes),
            "newest_note_age_hours": newest,
            "median_note_release_lag_hours_upper": round(statistics.median(upper), 1) if upper else None,
            "median_note_release_lag_hours_lower": round(statistics.median(lower), 1) if lower else None,
            "median_sync_interval_hours": round(statistics.median(gaps), 1) if gaps else None,
            "token": _token_info(store, p.key, now),
        }
    return report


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
        lines.append(f"  newest note age (h): {r['newest_note_age_hours']}")
        lines.append(f"  median release lag upper (h): {r['median_note_release_lag_hours_upper']}")
        lines.append(f"  median release lag lower (h): {r['median_note_release_lag_hours_lower']}")
        lines.append(f"  median sync interval (h): {r['median_sync_interval_hours']}")
        lines.append(
            f"  token: present={t['present']} refresh={t['has_refresh_token']} "
            f"access_expires_in_min={t['access_expires_in_min']} "
            f"token_lifetimes_at_issue_days={t['token_lifetimes_at_issue_days']}"
        )
    return "\n".join(lines)
