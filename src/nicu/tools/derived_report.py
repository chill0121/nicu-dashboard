"""Counts-only report of the derived tables, for the real-data check (plan 2, task 12).

The output is meant to be pasted into an assistant, so it holds only counts, fixed
vocabularies (schema enums, statuses, guard keys), sanitized role labels (NUCC code plus
a display that passes notes_report.sanitize_type_label), class names, numbers and day
offsets relative to today in the configured zone ("-1" = yesterday). Never note text,
quotes, free-text fields, ids, names, absolute dates or times, or error text.

Per patient (REPORT_KEYS, in this order):
- notes_total, notes_by_api_role: stored notes by NUCC role code and sanitized display.
- visits_by_role: extracted notes by author role (schema enum; anything else "(other)").
- feeds: extracted, with_volume, with_duration, idfs_present (feeds rows).
- latest_feed: day offset, volume_ml, duration_min, route, milk (enums), idfs_stated.
- brady_days: the tracker's 7-day strip, "-6".."0" -> count or None (not stated);
  brady_error: class name if the tracker raised (for example a naive note time).
- brady_rows: total, time_not_stated (NULL time_text), time_parsed (parse_clock
  accepts it), time_unparsed, period_stated.
- days_without_brady_rows: local days with extracted notes (at or before now), how many
  had no brady rows from any note, and per charting role the days that role wrote and
  how many of those had no brady rows in that role's notes (the false-zero risk). Only
  rows with count > 0 count as brady rows here (NULL, zero or negative counts do not).
- followups_by_source: lab, note, computed.
- extraction: per current note version, the status of the cfg.ai.model / PROMPT_VERSION
  row, or "pending"; tokens and usd: sums over that model and prompt.
- guard_drops (GUARD_KEYS), items_kept (items in the facts in use, and rows stored
  before guard counts were kept), guard_drop_pct = dropped items / (dropped items +
  kept items), where dropped items are the ITEM_DROP_KEYS counts only. ungrounded_fields
  (fields nulled on items that were kept) and duplicates (repeats removed) are not
  dropped items; ungrounded_pct and duplicates_pct give each per kept item.
- written_to_first_seen: first_seen minus written_at in buckets, for notes first seen
  after the first finished ok sync (earlier ones are "backfill"). The lag includes the
  sync interval (a note is first seen at the next sync after it appears), so these
  buckets alone cannot tell creation time from signing time; read them against the
  sync cadence.
- visit_times: visits.at values without a UTC offset, unparseable, or missing.
"""

import json
import re
import sqlite3
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from typing import get_args
from zoneinfo import ZoneInfo

from nicu.ai.client import error_kind
from nicu.config import Config
from nicu.derive import brady, followups
from nicu.derive.timeutil import today as local_today
from nicu.extract.quotes import DUPLICATES, LIST_FIELDS, UNGROUNDED
from nicu.extract.runner import GUARD_KEYS, STATUSES
from nicu.extract.schema import (
    PROMPT_VERSION,
    AuthorRole,
    FeedRoute,
    InvalidFacts,
    MilkType,
    parse_facts,
)
from nicu.tools.notes_report import sanitize_type_label

REPORT_KEYS = (
    "notes_total", "notes_by_api_role", "visits_by_role", "feeds", "latest_feed",
    "brady_days", "brady_error", "brady_rows", "days_without_brady_rows", "followups_by_source",
    "extraction", "tokens", "usd", "guard_drops", "items_kept", "guard_drop_pct",
    "ungrounded_pct", "duplicates_pct", "written_to_first_seen", "visit_times",
)  # fmt: skip
OTHER = "(other)"
ROLES = frozenset(get_args(AuthorRole))
ROUTES = frozenset(get_args(FeedRoute))
MILKS = frozenset(get_args(MilkType))
FOLLOWUP_SOURCES = ("lab", "note", "computed")
LAG_BUCKETS = ("backfill", "negative", "<1h", "1-6h", "6-24h", "1-3d", ">3d", "unknown")
_LAG_UPPER = (("<1h", 1), ("1-6h", 6), ("6-24h", 24), ("1-3d", 72))
# Guard keys that count whole dropped items ("other" = unexpected keys, counted to be safe).
ITEM_DROP_KEYS = (*LIST_FIELDS, "respiratory_support", "other")
_NUCC_CODE = re.compile(r"[0-9A-Z]{10}")


def _parse(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _sorted(counter: Counter) -> dict:
    return dict(sorted(counter.items(), key=lambda kv: (-kv[1], kv[0])))


def _enum(value, allowed: frozenset) -> str:
    return value if value in allowed else OTHER


def _role_label(code, label) -> str:
    text = sanitize_type_label(label)
    if isinstance(code, str) and _NUCC_CODE.fullmatch(code):
        return f"{code} {text}"
    return text


def _notes_by_role(conn, key) -> tuple[int, dict]:
    c = Counter(
        _role_label(r[0], r[1])
        for r in conn.execute(
            "SELECT api_role_code, api_role_label FROM notes WHERE patient_key=?", (key,)
        )
    )
    return sum(c.values()), _sorted(c)


def _feeds(conn, key, tz, today: date) -> tuple[dict, dict | None]:
    r = conn.execute(
        "SELECT count(*), count(volume_ml), count(duration_min), count(idfs_text) FROM feeds"
        " WHERE patient_key=?",
        (key,),
    ).fetchone()
    counts = {"extracted": r[0], "with_volume": r[1], "with_duration": r[2], "idfs_present": r[3]}
    latest = conn.execute(
        "SELECT at, volume_ml, duration_min, route, milk, idfs_text FROM feeds"
        " WHERE patient_key=? AND at IS NOT NULL ORDER BY at DESC, doc_id DESC LIMIT 1",
        (key,),
    ).fetchone()
    at = _parse(latest[0]) if latest else None
    if at is None:
        return counts, None

    def num(v):
        return float(v) if isinstance(v, int | float) else None

    return counts, {
        "day": (at.astimezone(ZoneInfo(tz)).date() - today).days,
        "volume_ml": num(latest[1]),
        "duration_min": num(latest[2]),
        "route": _enum(latest[3], ROUTES),
        "milk": _enum(latest[4], MILKS),
        "idfs_stated": latest[5] is not None,
    }


def _brady_days(conn, key, tz, now) -> tuple[dict | None, str | None]:
    try:
        t = brady.tracker(conn, key, tz, now)
    except Exception as exc:  # noqa: BLE001 - class name only
        return None, error_kind(exc)[0]
    n = len(t.strip_7d)
    return {str(i - n + 1): v for i, (_, v) in enumerate(t.strip_7d)}, None


def _brady_rows(conn, key) -> dict:
    out = dict.fromkeys(("total", "time_not_stated", "time_parsed", "time_unparsed",
                         "period_stated"), 0)  # fmt: skip
    for time_text, period_text in conn.execute(
        "SELECT time_text, period_text FROM brady_events WHERE patient_key=?", (key,)
    ):
        out["total"] += 1
        if time_text is None:
            out["time_not_stated"] += 1
        elif brady.parse_clock(time_text) is not None:
            out["time_parsed"] += 1
        else:
            out["time_unparsed"] += 1
        if period_text is not None:
            out["period_stated"] += 1
    return out


def _days_without_brady(conn, key, tz, now) -> dict:
    zone = ZoneInfo(tz)
    with_rows = {
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT doc_id FROM brady_events WHERE patient_key=? AND count > 0", (key,)
        )
    }
    days: dict[date, list[tuple[str | None, bool]]] = {}
    for doc_id, at, role in conn.execute(
        "SELECT doc_id, at, role FROM visits WHERE patient_key=?", (key,)
    ):
        ts = _parse(at)
        if ts is None or ts > now:
            continue
        days.setdefault(ts.astimezone(zone).date(), []).append((role, doc_id in with_rows))
    by_role = {role: {"days": 0, "no_brady_rows": 0} for role in sorted(brady.CHARTING_ROLES)}
    none_any = 0
    for notes in days.values():
        if not any(has for _, has in notes):
            none_any += 1
        for role, slot in by_role.items():
            mine = [has for r, has in notes if r == role]
            if mine:
                slot["days"] += 1
                slot["no_brady_rows"] += not any(mine)
    return {"days_with_notes": len(days), "no_brady_rows": none_any, "by_role": by_role}


def _followups(conn, key, tz, now) -> dict:
    out = dict.fromkeys(FOLLOWUP_SOURCES, 0)
    for item in followups.compute(conn, key, tz, now):
        out[item.source if item.source in out else "computed"] += 1
    return out


def _items(facts_json) -> int | None:
    try:
        f = parse_facts(facts_json)
    except InvalidFacts:
        return None
    return (len(f.feeds) + len(f.brady_events) + len(f.measurements) + len(f.events)
            + (f.respiratory_support is not None))  # fmt: skip


def _extraction(conn, key, model) -> dict:
    statuses = Counter()
    drops = dict.fromkeys(GUARD_KEYS, 0)
    kept = {"items": 0, "rows_without_guard_counts": 0}
    rows = conn.execute(
        "SELECT f.status, f.facts_json, f.guard_json FROM notes n LEFT JOIN note_facts f"
        " ON f.patient_key=n.patient_key AND f.doc_id=n.doc_id AND f.doc_version=n.doc_version"
        " AND f.prompt_version=? AND f.model=?"
        " WHERE n.patient_key=? AND n.status='ok' AND n.text IS NOT NULL AND n.text != ''"
        " AND n.doc_version IS NOT NULL",
        (PROMPT_VERSION, model, key),
    )
    for status, facts_json, guard_json in rows:
        if status is None:
            statuses["pending"] += 1
            continue
        statuses[status if status in STATUSES else "other"] += 1
        if status != "ok" or facts_json is None:
            continue
        kept["items"] += _items(facts_json) or 0
        try:
            guard = json.loads(guard_json) if guard_json is not None else None
        except ValueError:
            guard = None
        if not isinstance(guard, dict):
            kept["rows_without_guard_counts"] += 1
            continue
        for k, n in guard.items():
            if isinstance(n, int) and not isinstance(n, bool) and n > 0:
                drops[k if k in drops else "other"] += n
    extraction = {s: statuses[s] for s in (*STATUSES, "other", "pending")}
    r = conn.execute(
        "SELECT coalesce(sum(input_tokens),0), coalesce(sum(output_tokens),0), coalesce(sum(usd),0)"
        " FROM note_facts WHERE patient_key=? AND model=? AND prompt_version=?",
        (key, model, PROMPT_VERSION),
    ).fetchone()
    dropped = sum(drops[k] for k in ITEM_DROP_KEYS)
    total = dropped + kept["items"]

    def per_kept(n: int) -> float | None:
        return round(100 * n / kept["items"], 1) if kept["items"] else None

    pct = round(100 * dropped / total, 1) if total else None
    return {
        "extraction": extraction,
        "tokens": {"input": int(r[0]), "output": int(r[1])},
        "usd": float(r[2]),
        "guard_drops": drops,
        "items_kept": kept,
        "guard_drop_pct": pct,
        "ungrounded_pct": per_kept(drops[UNGROUNDED]),
        "duplicates_pct": per_kept(drops[DUPLICATES]),
    }


def _first_ok_sync_end(conn, key) -> datetime | None:
    row = conn.execute(
        "SELECT r.finished_at FROM sync_runs r JOIN sync_patient_results p ON p.run_id=r.id"
        " WHERE p.patient_key=? AND p.status='ok' AND r.finished_at IS NOT NULL"
        " ORDER BY r.id LIMIT 1",
        (key,),
    ).fetchone()
    return _parse(row[0]) if row else None


def _lag_bucket(hours: float) -> str:
    if hours < 0:
        return "negative"
    for name, upper in _LAG_UPPER:
        if hours < upper:
            return name
    return ">3d"


def _lags(conn, key) -> dict:
    out = dict.fromkeys(LAG_BUCKETS, 0)
    cutoff = _first_ok_sync_end(conn, key)
    for written, seen in conn.execute(
        "SELECT written_at, first_seen FROM notes WHERE patient_key=?", (key,)
    ):
        seen_at, written_at = _parse(seen), _parse(written)
        if seen_at is not None and (cutoff is None or seen_at <= cutoff):
            out["backfill"] += 1
        elif seen_at is None or written_at is None:
            out["unknown"] += 1
        else:
            out[_lag_bucket((seen_at - written_at) / timedelta(hours=1))] += 1
    return out


def _visit_times(conn, key) -> dict:
    out = {"without_offset": 0, "unparseable": 0, "missing": 0}
    for (at,) in conn.execute("SELECT at FROM visits WHERE patient_key=?", (key,)):
        if at is None:
            out["missing"] += 1
            continue
        try:
            dt = datetime.fromisoformat(at) if isinstance(at, str) else None
        except ValueError:
            dt = None
        if dt is None:
            out["unparseable"] += 1
        elif dt.tzinfo is None or dt.utcoffset() is None:
            out["without_offset"] += 1
    return out


def build(conn: sqlite3.Connection, cfg: Config, now: datetime) -> dict:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    tz = cfg.timezone
    today = local_today(now, tz)
    report = {}
    for p in cfg.patients:
        key = p.key
        total, by_role = _notes_by_role(conn, key)
        visits = Counter(
            _enum(r[0], ROLES) for r in conn.execute("SELECT role FROM visits WHERE patient_key=?", (key,))
        )
        feeds, latest = _feeds(conn, key, tz, today)
        days, err = _brady_days(conn, key, tz, now)
        ext = _extraction(conn, key, cfg.ai.model)
        r = {
            "notes_total": total,
            "notes_by_api_role": by_role,
            "visits_by_role": _sorted(visits),
            "feeds": feeds,
            "latest_feed": latest,
            "brady_days": days,
            "brady_error": err,
            "brady_rows": _brady_rows(conn, key),
            "days_without_brady_rows": _days_without_brady(conn, key, tz, now),
            "followups_by_source": _followups(conn, key, tz, now),
            **ext,
            "written_to_first_seen": _lags(conn, key),
            "visit_times": _visit_times(conn, key),
        }
        report[key] = {k: r[k] for k in REPORT_KEYS}
    return report


def _kv(d: dict) -> str:
    return ", ".join(f"{k}={v}" for k, v in d.items()) or "none"


def _num(v) -> str:
    if v is None:
        return "ns"
    return f"{v:.0f}" if float(v).is_integer() else f"{v:.1f}"


def _pct(v: float | None) -> str:
    return "n/a" if v is None else f"{v:.1f}%"


def format_report(report: dict) -> str:
    lines = []
    for key, r in report.items():
        lines.append(f"{key}:")
        lines.append(f"  notes: total={r['notes_total']}")
        lines.append("  notes by api role: " + _kv(r["notes_by_api_role"]))
        lines.append("  visits by role: " + _kv(r["visits_by_role"]))
        lines.append("  feeds: " + _kv(r["feeds"]))
        lf = r["latest_feed"]
        lines.append(
            "  latest feed: "
            + (
                f"day {lf['day']} volume_ml={_num(lf['volume_ml'])} "
                f"duration_min={_num(lf['duration_min'])} route={lf['route']} "
                f"milk={lf['milk']} idfs_stated={'yes' if lf['idfs_stated'] else 'no'}"
                if lf
                else "none"
            )
        )
        if r["brady_days"] is None:
            lines.append(f"  brady per day: unavailable ({r['brady_error']})")
        else:
            lines.append(
                "  brady per day (ns = not stated): "
                + " ".join(f"{d}={_num(v)}" for d, v in r["brady_days"].items())
            )
        lines.append("  brady rows: " + _kv(r["brady_rows"]))
        d = r["days_without_brady_rows"]
        lines.append(
            f"  days with notes: {d['days_with_notes']}, without brady rows: {d['no_brady_rows']}"
        )
        lines.append(
            "  without brady rows by charting role (no rows/days): "
            + ", ".join(f"{role}={v['no_brady_rows']}/{v['days']}" for role, v in d["by_role"].items())
        )
        lines.append("  follow-ups by source: " + _kv(r["followups_by_source"]))
        lines.append("  extraction: " + _kv(r["extraction"]))
        t = r["tokens"]
        lines.append(f"  tokens: input={t['input']} output={t['output']} usd=${r['usd']:.2f}")
        lines.append("  guard drops: " + _kv(r["guard_drops"]))
        lines.append(
            f"  items kept: {r['items_kept']['items']}"
            f" (rows without guard counts: {r['items_kept']['rows_without_guard_counts']});"
            f" item drop rate: {_pct(r['guard_drop_pct'])};"
            f" ungrounded_fields per kept item: {_pct(r['ungrounded_pct'])};"
            f" duplicates per kept item: {_pct(r['duplicates_pct'])}"
        )
        lines.append(
            "  written_at to first_seen (includes the sync interval): "
            + _kv(r["written_to_first_seen"])
        )
        lines.append("  visit times: " + _kv(r["visit_times"]))
    return "\n".join(lines)
