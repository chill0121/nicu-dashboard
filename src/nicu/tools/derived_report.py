"""Counts-only report of the derived tables, for the real-data check (plan 2, task 12).

The output is meant to be pasted into an assistant, so it holds only counts, fixed
vocabularies (schema enums, statuses, guard keys), sanitized role labels (NUCC code plus
a display that passes notes_report.sanitize_type_label), class names, numbers and day
offsets relative to today in the configured zone ("-1" = yesterday). Never note text,
quotes, free-text fields, ids, names, absolute dates or times, or error text.

Per patient (REPORT_KEYS, in this order):
- notes_total, notes_by_api_role: stored notes by NUCC role code and sanitized display.
- visits_by_role: extracted notes by author role (schema enum; anything else "(other)").
- feeds: extracted, with_volume, with_duration (observed feeds rows).
- latest_feed: day offset, volume_ml, duration_min, route, milk (enums), idfs_stated
  (the latest idfs_scores entry by note time has a score).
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

Diagnostics for tuning the guard and the time parser (task 13), over the same rows as
`extraction` (ok rows of the current note versions for cfg.ai.model / PROMPT_VERSION):
- reasons: rows {with_reasons, without_reasons} (rows stored before reason counting
  have none) and by_family {measurements, feeds, brady, events, resp} -> every reason in
  quotes.REASONS, summed from guard_json. The guard never drops for a period, so
  brady.period_out_of_scope counts the kept brady_events rows whose period_text the
  tracker excludes (not clearly at most 24 hours).
- ungrounded_by_field: time_text, event_date_text, period_text nulled and routes set to
  not_stated by the guard (quotes.UNGROUNDED_FIELDS).
- brady_time_shapes: time_text sorted into TIME_SHAPES by pattern only (the text is
  never printed). kept: brady_events rows; raw: brady items in raw_json (pre-guard),
  None when no row has raw_json. *_parsed: how many in each shape parse_clock accepts.
- yield: pre-guard (raw_json) vs kept (facts_json) over the rows that have raw_json:
  notes with a weight, measurement items, feed items, feeds with volume and duration,
  IDFS items, feeding orders, intake items and notes with brady_status none_reported.
  None (printed n/a) when no row has raw_json.

facts-v2 tables (task 14a), counts only:
- brady_status_days: brady_status rows per local day "-6".."0" (notes at or before now)
  -> {events, none_reported, not_mentioned}; other stored values are not counted.
- feeding_orders: extracted, with_volume, with_duration, with_cal.
- intakes: extracted. idfs: extracted (idfs_scores rows).

Derive layer v2 (task 14b):
- brady_day_flags: the tracker's day flags "-6".."0" as fixed tokens count (a stated
  count), some (events, count not stated), none (none_reported, 0), none_partial (a none for one shift or part of the day only, not
  a 0), ns (not stated);
  None when the tracker raised (see brady_error).
- followups_by_source counts items after dedupe (note items by quote across days, labs
  one item per day); followups_hidden: per source, how many of those `visible` hides
  (lab days older than 3 local days, note items absent from notes for over 3 days,
  items reviewed over 3 days ago).
- undatable_rows: brady event rows of known notes whose event_date_text gave no usable
  date (unparseable, or more than 60 days old); the tracker ignores them. None when the
  tracker raised.
- feeding_card: presence only, as booleans: order (a current order), volume (that order
  states a per-feed volume), idfs (latest IDFS scores), intake (an intake row).
"""

import html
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
from nicu.derive.feeding import feeding_card, latest_feeding
from nicu.derive.timeutil import today as local_today
from nicu.extract.quotes import (
    DUPLICATES,
    FAMILIES,
    LIST_FIELDS,
    REASONS,
    SINGLE_FIELDS,
    UNGROUNDED,
    UNGROUNDED_FIELDS,
    normalize,
)
from nicu.extract.runner import GUARD_KEYS, STATUSES
from nicu.extract.schema import (
    PROMPT_VERSION,
    AuthorRole,
    BradyStatus,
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
    "reasons", "ungrounded_by_field", "brady_time_shapes", "yield",
    "brady_status_days", "feeding_orders", "intakes", "idfs",
    "brady_day_flags", "followups_hidden", "feeding_card", "undatable_rows",
)  # fmt: skip
OTHER = "(other)"
ROLES = frozenset(get_args(AuthorRole))
ROUTES = frozenset(get_args(FeedRoute))
MILKS = frozenset(get_args(MilkType))
BRADY_STATUSES = get_args(BradyStatus)
FOLLOWUP_SOURCES = ("lab", "note", "computed")
DAY_FLAG_TOKENS = {brady.FLAG_COUNT: "count", brady.FLAG_SOME: "some",
                   brady.FLAG_NONE: "none", brady.FLAG_NONE_PARTIAL: "none_partial",
                   brady.FLAG_STANDING: "standing",
                   brady.FLAG_NOT_STATED: "ns"}  # fmt: skip
# Roles that normally chart bradycardia: the days_without_brady_rows diagnostic only. The
# tracker no longer reads roles (task 14b: a zero needs brady_status none_reported).
CHARTING_ROLES = frozenset(
    {"physician_neonatology", "physician_other", "nurse", "respiratory_therapy"}
)
LAG_BUCKETS = ("backfill", "negative", "<1h", "1-6h", "6-24h", "1-3d", ">3d", "unknown")
_LAG_UPPER = (("<1h", 1), ("1-6h", 6), ("6-24h", 24), ("1-3d", 72))
# Guard keys that count whole dropped items ("other" = unexpected keys, counted to be safe).
ITEM_DROP_KEYS = (*LIST_FIELDS, *SINGLE_FIELDS, "other")
_NUCC_CODE = re.compile(r"[0-9A-Z]{10}")
TIME_SHAPES = (
    "clock_24h_colon", "clock_24h_compact", "clock_12h_ampm", "hour_ambiguous_no_ampm",
    "vague_word", "range", "multiple_times", "relative", "other", "empty",
)  # fmt: skip
_AMPM = r"(?:\s*[ap]\.?\s*m\b\.?)"
_CLOCK = r"\d{1,4}(?::\d{2})?" + _AMPM + "?"
_TIME_TOKEN = re.compile(r"(?<![\w:.])(\d{1,2}:\d{2}|\d{1,4})(" + _AMPM + r")?(?![\d:])")
_RELATIVE = re.compile(r"\b(?:ago|prior)\b")
_RANGE = re.compile(
    r"(?<![\w:.])" + _CLOCK + r"\s*(?:-|to|until|through|thru)\s*" + _CLOCK + r"(?![\d:])"
    r"|\bbetween\b.*\d.*\band\b.*\d"
)
_VAGUE = re.compile(
    r"\b(?:overnight|night|nights|tonight|morning|afternoon|evening|day|daytime|shift|noon|"
    r"midnight|early|late|earlier|today|yesterday|cares?|feeds?|feeding|sleep|sleeping|"
    r"during|am|pm)\b"
)


def time_shape(text) -> str:
    """The TIME_SHAPES bucket of a brady time_text, by pattern only."""
    if not isinstance(text, str) or not text.strip():
        return "empty"
    s = normalize(html.unescape(text))
    if _RELATIVE.search(s):
        return "relative"
    if _RANGE.search(s):
        return "range"
    tokens = list(_TIME_TOKEN.finditer(s))
    if len(tokens) > 1:
        return "multiple_times"
    if not tokens:
        return "vague_word" if _VAGUE.search(s) else "other"
    clock, ampm = tokens[0].group(1), tokens[0].group(2)
    if ampm:
        return "clock_12h_ampm"
    if ":" in clock:
        hour, minute = (int(x) for x in clock.split(":"))
        if minute > 59 or hour > 23:
            return "other"
        if hour <= 12 and not (clock.startswith("0") and hour <= 9):
            return "hour_ambiguous_no_ampm"
        return "clock_24h_colon"
    if len(clock) >= 3:
        hour, minute = int(clock[:-2]), int(clock[-2:])
        return "clock_24h_compact" if hour <= 23 and minute <= 59 else "other"
    return "hour_ambiguous_no_ampm" if int(clock) <= 12 else "other"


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
        "SELECT count(*), count(volume_ml), count(duration_min) FROM feeds WHERE patient_key=?",
        (key,),
    ).fetchone()
    counts = {"extracted": r[0], "with_volume": r[1], "with_duration": r[2]}
    latest = latest_feeding(conn, key)
    at = _parse(latest.at) if latest else None
    if at is None:
        return counts, None

    def num(v):
        return float(v) if isinstance(v, int | float) else None

    return counts, {
        "day": (at.astimezone(ZoneInfo(tz)).date() - today).days,
        "volume_ml": num(latest.volume_ml),
        "duration_min": num(latest.duration_min),
        "route": _enum(latest.route, ROUTES),
        "milk": _enum(latest.milk, MILKS),
        "idfs_stated": latest.idfs_readiness is not None or latest.idfs_quality is not None,
    }


def _brady_status_days(conn, key, tz, now, today: date) -> dict:
    zone = ZoneInfo(tz)
    days = {str(-i): dict.fromkeys(BRADY_STATUSES, 0) for i in range(brady.STRIP_DAYS - 1, -1, -1)}
    for at, status in conn.execute(
        "SELECT at, status FROM brady_status WHERE patient_key=?", (key,)
    ):
        ts = _parse(at)
        if ts is None or ts > now or status not in BRADY_STATUSES:
            continue
        slot = days.get(str((ts.astimezone(zone).date() - today).days))
        if slot is not None:
            slot[status] += 1
    return days


def _v2_counts(conn, key) -> dict:
    o = conn.execute(
        "SELECT count(*), count(volume_ml), count(duration_min), count(cal_per_oz)"
        " FROM feeding_orders WHERE patient_key=?",
        (key,),
    ).fetchone()

    def rows(table: str) -> int:
        return conn.execute(f"SELECT count(*) FROM {table} WHERE patient_key=?", (key,)).fetchone()[0]

    return {
        "feeding_orders": {"extracted": o[0], "with_volume": o[1], "with_duration": o[2],
                           "with_cal": o[3]},
        "intakes": {"extracted": rows("intakes")},
        "idfs": {"extracted": rows("idfs_scores")},
    }  # fmt: skip


def _brady_days(conn, key, tz, now) -> tuple[dict | None, dict | None, int | None, str | None]:
    try:
        t = brady.tracker(conn, key, tz, now)
    except Exception as exc:  # noqa: BLE001 - class name only
        return None, None, None, error_kind(exc)[0]
    n = len(t.strip_7d)
    days = {str(i - n + 1): v for i, (_, v) in enumerate(t.strip_7d)}
    flags = {
        str(i - n + 1): DAY_FLAG_TOKENS.get(t.day_flags_7d.get(d), "ns")
        for i, (d, _) in enumerate(t.strip_7d)
    }
    return days, flags, t.undatable_rows, None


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
    by_role = {role: {"days": 0, "no_brady_rows": 0} for role in sorted(CHARTING_ROLES)}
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


def _followups(conn, key, tz, now) -> tuple[dict, dict]:
    out = dict.fromkeys(FOLLOWUP_SOURCES, 0)
    hidden = dict.fromkeys(FOLLOWUP_SOURCES, 0)
    items = followups.compute(conn, key, tz, now)
    shown = {id(i) for i in followups.visible(items, now)}
    for item in items:
        source = item.source if item.source in out else "computed"
        out[source] += 1
        hidden[source] += id(item) not in shown
    return out, hidden


def _feeding_card(conn, key, tz, now) -> dict:
    card = feeding_card(conn, key, tz, now)
    return {
        "order": card.order is not None,
        "volume": card.order is not None and card.order.volume_ml is not None,
        "idfs": card.idfs is not None,
        "intake": card.intake is not None,
    }


def _items(facts_json) -> int | None:
    try:
        f = parse_facts(facts_json)
    except InvalidFacts:
        return None
    return (sum(len(getattr(f, name)) for name in LIST_FIELDS)
            + sum(getattr(f, name) is not None for name in SINGLE_FIELDS))  # fmt: skip


def _extraction(conn, key, model) -> dict:
    statuses = Counter()
    drops = dict.fromkeys(GUARD_KEYS, 0)
    kept = {"items": 0, "rows_without_guard_counts": 0}
    diag = _Diagnostics()
    rows = conn.execute(
        "SELECT f.status, f.facts_json, f.guard_json, f.raw_json FROM notes n LEFT JOIN note_facts f"
        " ON f.patient_key=n.patient_key AND f.doc_id=n.doc_id AND f.doc_version=n.doc_version"
        " AND f.prompt_version=? AND f.model=?"
        " WHERE n.patient_key=? AND n.status='ok' AND n.text IS NOT NULL AND n.text != ''"
        " AND n.doc_version IS NOT NULL",
        (PROMPT_VERSION, model, key),
    )
    for status, facts_json, guard_json, raw_json in rows:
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
        diag.add_row(facts_json, guard, raw_json)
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
        "_diag": diag,
    }


def _count(n) -> int:
    return n if type(n) is int and n > 0 else 0


def _shapes() -> dict[str, int]:
    return dict.fromkeys(TIME_SHAPES, 0)


def _pair() -> dict[str, int]:
    return {"raw": 0, "kept": 0}


class _Diagnostics:
    """Reason counts, pre-guard time shapes and yield, from the rows in use."""

    YIELD_KEYS = ("notes_with_weight", "measurement_items", "feed_items", "feeds_with_volume",
                  "feeds_with_duration", "idfs_items", "feeding_orders", "intake_items",
                  "brady_none_reported")  # fmt: skip

    def __init__(self):
        self.reasons = {fam: dict.fromkeys(REASONS, 0) for fam in FAMILIES}
        self.by_field = dict.fromkeys(UNGROUNDED_FIELDS, 0)
        self.rows = {"with_reasons": 0, "without_reasons": 0}
        self.raw_rows = 0
        self.raw_shapes, self.raw_parsed = _shapes(), _shapes()
        self.yield_ = {k: _pair() for k in self.YIELD_KEYS}

    def add_row(self, facts_json, guard, raw_json) -> None:
        reasons = guard.get("reasons") if isinstance(guard, dict) else None
        if isinstance(reasons, dict):
            self.rows["with_reasons"] += 1
            for fam, counts in self.reasons.items():
                stored = reasons.get(fam)
                if isinstance(stored, dict):
                    for reason in counts:
                        counts[reason] += _count(stored.get(reason))
            fields = guard.get("ungrounded_by_field")
            if isinstance(fields, dict):
                for name in self.by_field:
                    self.by_field[name] += _count(fields.get(name))
        else:
            self.rows["without_reasons"] += 1
        if raw_json is None:
            return
        try:
            raw, kept = parse_facts(raw_json), parse_facts(facts_json)
        except InvalidFacts:
            return
        self.raw_rows += 1
        for b in raw.brady_events:
            shape = time_shape(b.time_text)
            self.raw_shapes[shape] += 1
            self.raw_parsed[shape] += brady.parse_clock(b.time_text) is not None
        for side, facts in (("raw", raw), ("kept", kept)):
            y = self.yield_
            y["notes_with_weight"][side] += any(m.kind == "weight_g" for m in facts.measurements)
            y["measurement_items"][side] += len(facts.measurements)
            y["feed_items"][side] += len(facts.feeds)
            y["feeds_with_volume"][side] += sum(f.volume_ml is not None for f in facts.feeds)
            y["feeds_with_duration"][side] += sum(f.duration_min is not None for f in facts.feeds)
            y["idfs_items"][side] += len(facts.idfs)
            y["feeding_orders"][side] += facts.feeding_order is not None
            y["intake_items"][side] += len(facts.intakes)
            y["brady_none_reported"][side] += facts.brady_status == "none_reported"

    def report(self, conn, key) -> dict:
        kept_shapes, kept_parsed = _shapes(), _shapes()
        out_of_scope = 0
        for time_text, period_text in conn.execute(
            "SELECT time_text, period_text FROM brady_events WHERE patient_key=?", (key,)
        ):
            shape = time_shape(time_text)
            kept_shapes[shape] += 1
            kept_parsed[shape] += brady.parse_clock(time_text) is not None
            if isinstance(period_text, str) and not brady.period_is_short(period_text):
                out_of_scope += 1
        by_family = {fam: dict(c) for fam, c in self.reasons.items()}
        by_family["brady"]["period_out_of_scope"] += out_of_scope
        has_raw = self.raw_rows > 0
        return {
            "reasons": {"rows": dict(self.rows), "by_family": by_family},
            "ungrounded_by_field": dict(self.by_field),
            "brady_time_shapes": {
                "kept": kept_shapes,
                "kept_parsed": kept_parsed,
                "raw": dict(self.raw_shapes) if has_raw else None,
                "raw_parsed": dict(self.raw_parsed) if has_raw else None,
            },
            "yield": (
                {"rows_with_raw": self.raw_rows, **{k: dict(v) for k, v in self.yield_.items()}}
                if has_raw
                else None
            ),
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
        days, flags, undatable, err = _brady_days(conn, key, tz, now)
        fu, fu_hidden = _followups(conn, key, tz, now)
        ext = _extraction(conn, key, cfg.ai.model)
        diag = ext.pop("_diag").report(conn, key)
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
            "followups_by_source": fu,
            **ext,
            "written_to_first_seen": _lags(conn, key),
            "visit_times": _visit_times(conn, key),
            **diag,
            "brady_status_days": _brady_status_days(conn, key, tz, now, today),
            **_v2_counts(conn, key),
            "brady_day_flags": flags,
            "followups_hidden": fu_hidden,
            "feeding_card": _feeding_card(conn, key, tz, now),
            "undatable_rows": undatable,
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
        _format_diagnostics(lines, r)
        lines.append(
            "  brady status per day (events/none_reported/not_mentioned): "
            + " ".join(
                f"{d}=" + "/".join(str(c[s]) for s in BRADY_STATUSES)
                for d, c in r["brady_status_days"].items()
            )
        )
        lines.append("  feeding orders: " + _kv(r["feeding_orders"]))
        lines.append("  intakes: " + _kv(r["intakes"]))
        lines.append("  idfs: " + _kv(r["idfs"]))
        if r["brady_day_flags"] is None:
            lines.append(f"  brady day flags: unavailable ({r['brady_error']})")
        else:
            lines.append(
                "  brady day flags: "
                + " ".join(f"{d}={v}" for d, v in r["brady_day_flags"].items())
            )
        u = r["undatable_rows"]
        lines.append(f"  brady rows with an unusable date: {'n/a' if u is None else u}")
        lines.append("  follow-ups hidden by the 3-day rules: " + _kv(r["followups_hidden"]))
        lines.append(
            "  feeding card present: "
            + ", ".join(f"{k}={'yes' if v else 'no'}" for k, v in r["feeding_card"].items())
        )
    return "\n".join(lines)


def _format_diagnostics(lines: list[str], r: dict) -> None:
    rows = r["reasons"]["rows"]
    lines.append(
        f"  guard drop reasons (rows with reasons: {rows['with_reasons']},"
        f" without: {rows['without_reasons']}):"
    )
    for fam, counts in r["reasons"]["by_family"].items():
        lines.append(f"    {fam}: " + _kv(counts))
    lines.append("  ungrounded fields: " + _kv(r["ungrounded_by_field"]))
    shapes = r["brady_time_shapes"]
    lines.append("  brady time_text shapes (kept rows): " + _kv(shapes["kept"]))
    lines.append("  brady time_text parsed by shape (kept rows): " + _kv(shapes["kept_parsed"]))
    if shapes["raw"] is None:
        lines.append("  brady time_text shapes (pre-guard): n/a (no pre-guard facts stored)")
    else:
        lines.append("  brady time_text shapes (pre-guard): " + _kv(shapes["raw"]))
        lines.append("  brady time_text parsed by shape (pre-guard): " + _kv(shapes["raw_parsed"]))
    y = r["yield"]
    if y is None:
        lines.append("  yield (pre-guard -> kept): n/a (no pre-guard facts stored)")
        return
    names = (("weight notes", "notes_with_weight"), ("measurements", "measurement_items"),
             ("feeds", "feed_items"), ("with volume", "feeds_with_volume"),
             ("with duration", "feeds_with_duration"), ("idfs", "idfs_items"),
             ("orders", "feeding_orders"), ("intakes", "intake_items"),
             ("brady none_reported", "brady_none_reported"))  # fmt: skip
    lines.append(
        f"  yield (pre-guard -> kept, rows with pre-guard facts: {y['rows_with_raw']}): "
        + ", ".join(f"{label} {y[k]['raw']}->{y[k]['kept']}" for label, k in names)
    )
