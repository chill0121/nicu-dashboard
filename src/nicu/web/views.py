"""View models: plain dataclasses built from the derive layer, rendered by templates.

Pure functions over a connection. Texts that the derive layer already produces (brady
today / since-last text) are passed through, never rebuilt. Every text field is a
non-empty string ("not stated" when the notes do not say). Every query is keyed by the
patient key, so one twin's rows never reach another twin's card.
"""

import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from nicu.config import DEFAULT_TIMEZONE, Config, PatientConfig
from nicu.derive import brady, followups
from nicu.derive.age import age_info
from nicu.derive.feeding import feeding_card
from nicu.derive.growth import Point, daily_points, growth
from nicu.derive.timeutil import local_day
from nicu.derive.timeutil import today as local_today
from nicu.derive.visits import NAIVE_NOW, aware_utc, last_seen

NOT_STATED = "not stated"
NEVER = "never"
TAG_NOTE = "from note"
TAG_MEASURED = "measured"
NEW_RESULTS_WINDOW = timedelta(hours=24)
PREVIEW_CHARS = 200
LAB_TREND_POINTS = 6
LAB_FLAG_TEXT = {
    "H": "high",
    "HH": "critical high",
    "L": "low",
    "LL": "critical low",
    "A": "abnormal",
}
FOLLOWUP_SOURCE_TEXT = {
    "lab": "From labs",
    "note": "From note",
    "computed": "Calculated",
}


@dataclass(frozen=True)
class FollowUpVM:
    dedupe_key: str
    label: str
    category: str
    source_text: str
    reviewed: bool
    reviewed_by_text: str
    quote_available: bool


@dataclass(frozen=True)
class TwinCardVM:
    key: str
    label: str
    age_text: str
    stay_text: str
    weight_text: str
    weight_change_text: str
    trend: list[float]
    length_head_text: str
    feeding_text: str
    brady_text: str
    brady_strip: list[tuple[str, int | None, str]]
    resp_text: str
    visits: list[tuple[str, str]]
    new_results_text: str
    notable_text: str
    followups: list[FollowUpVM] = field(default_factory=list)
    tags: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class OverviewVM:
    updated_at_text: str
    last_run_ok: bool
    last_success_text: str | None
    followup_count: int
    cards: list[TwinCardVM]


@dataclass(frozen=True)
class HeaderVM:
    key: str
    label: str
    age_text: str
    stay_text: str


@dataclass(frozen=True)
class GrowthVM:
    weight: list[tuple[date, float]]
    length: list[tuple[date, float]]
    head: list[tuple[date, float]]
    latest_text: str
    change_text: str
    length_head_text: str
    tags: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class FeedingVM:
    order_text: str
    latest_feed_text: str
    idfs_text: str
    intake_text: str
    intake_series: list[tuple[date, float]]
    tag: str = ""


@dataclass(frozen=True)
class BradyVM:
    text: str
    strip: list[tuple[str, int | None, str]]
    total_text: str


@dataclass(frozen=True)
class LabVM:
    name: str
    value_text: str
    flag: str
    flag_text: str
    flagged: bool
    at_local: str
    is_new: bool
    trend: list[float]


@dataclass(frozen=True)
class NoteVM:
    doc_id: str
    written_local: str
    type_label: str
    role_label: str
    preview: str
    version_count: int
    text: str = ""


@dataclass(frozen=True)
class DetailVM:
    header: HeaderVM
    followups: list[FollowUpVM]
    growth: GrowthVM
    feeding: FeedingVM
    brady: BradyVM
    labs: list[LabVM]
    notes: list[NoteVM]
    summary: object | None = None  # SummaryVM arrives with the summary tasks


def fmt_weight(grams: float | None) -> str:
    return NOT_STATED if grams is None else f"{grams:,.0f} g"


def fmt_rel_day(at: datetime, now: datetime, tz: str) -> str:
    """today / yesterday / N days ago, by local calendar days in `tz`."""
    n = (local_today(now, tz) - local_day(at.isoformat(), tz)).days
    if n <= 0:
        return "today"
    return "yesterday" if n == 1 else f"{n} days ago"


def _fmt_local(dt: datetime, tz: str) -> str:
    return f"{dt.astimezone(ZoneInfo(tz)):%a %b %-d, %-I:%M %p}"


def _parse(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
    except ValueError:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _tag(point: Point | None) -> str:
    if point is None:
        return ""
    return TAG_MEASURED if point.source == "api" else TAG_NOTE


def _num(x: float) -> str:
    return f"{x:g}"


def _run_status(conn: sqlite3.Connection, tz: str) -> tuple[str, bool, str | None]:
    """(updated_at_text, last_run_ok, last_success_text) from finished sync runs."""
    latest = conn.execute(
        "SELECT status FROM sync_runs WHERE finished_at IS NOT NULL "
        "ORDER BY finished_at DESC, id DESC LIMIT 1"
    ).fetchone()
    ok = conn.execute(
        "SELECT finished_at FROM sync_runs WHERE status='ok' AND finished_at IS NOT NULL "
        "ORDER BY finished_at DESC, id DESC LIMIT 1"
    ).fetchone()
    when = _parse(ok["finished_at"]) if ok else None
    success = _fmt_local(when, tz) if when else None
    return success or NEVER, bool(latest and latest["status"] == "ok"), success


def _age_texts(
    p: PatientConfig, stay: dict | None, today: date, tz: str
) -> tuple[str, str]:
    info = age_info(p, stay, today, tz=tz)
    age = f"Day {info.day_of_life}, corrected {info.corrected_weeks}w{info.corrected_days}d"
    if info.stay_days is None:
        return age, NOT_STATED
    return age, f"{info.stay_days} day{'' if info.stay_days == 1 else 's'} in NICU"


def _weight_texts(g) -> tuple[str, str, list[float]]:
    if g.latest is None:
        return NOT_STATED, NOT_STATED, []
    if g.change_g is None:
        change = NOT_STATED
    elif round(g.change_g) == 0:
        change = "no change since last weight"
    else:
        change = f"{g.change_g:+,.0f} g since last weight"
    return fmt_weight(g.latest.value), change, [p.value for p in g.trend_7d]


def _length_head(g) -> tuple[str, str]:
    parts = []
    if g.length is not None:
        parts.append(f"length {_num(g.length.value)} cm")
    if g.head is not None:
        parts.append(f"head {_num(g.head.value)} cm")
    points = [p for p in (g.length, g.head) if p is not None]
    tags = {_tag(p) for p in points}
    return ", ".join(parts) or NOT_STATED, tags.pop() if len(tags) == 1 else ""


def _feeding_parts(conn, key: str, now: datetime) -> tuple[str, str, str, str]:
    """(order, latest feed, intake, IDFS) texts; "" for a part the notes do not state."""
    card = feeding_card(conn, key, "", now)
    order = feed = intake = idfs = ""
    o = card.order
    if o is not None:
        bits = []
        if o.volume_ml is not None:
            vol = f"{_num(o.volume_ml)} mL"
            if o.duration_min is not None:
                vol += f" over {_num(o.duration_min)} min"
            bits.append(vol)
        if o.route and o.route != "not_stated":
            bits.append(o.route.replace("_", " "))
        if o.cal_per_oz is not None:
            bits.append(f"{_num(o.cal_per_oz)} cal/oz")
        order = "ordered " + (", ".join(bits) if bits else "(details not stated)")
    f = card.latest_feed
    if f is not None and f.volume_ml is not None:
        feed = f"last feed {_num(f.volume_ml)} mL"
        if f.duration_min is not None:
            feed += f" over {_num(f.duration_min)} min"
        if f.route and f.route != "not_stated":
            feed += f", {f.route.replace('_', ' ')}"
    n = card.intake
    if n is not None and n.total_ml is not None:
        intake = f"intake {_num(n.total_ml)} mL"
        if n.ml_per_kg is not None:
            intake += f" ({_num(n.ml_per_kg)} mL/kg)"
    i = card.idfs
    if i is not None and (i.readiness is not None or i.quality is not None):
        scores = []
        if i.readiness is not None:
            scores.append(f"readiness {i.readiness}")
        if i.quality is not None:
            scores.append(f"quality {i.quality}")
        idfs = "IDFS " + ", ".join(scores)
    return order, feed, intake, idfs


def _feeding_text(conn, key: str, tz: str, now: datetime) -> str:
    order, feed, intake, idfs = _feeding_parts(conn, key, now)
    return "; ".join(p for p in (order, feed, intake, idfs) if p) or NOT_STATED


def _brady(conn, key: str, tz: str, now: datetime):
    t = brady.tracker(conn, key, tz, now)
    text = t.today_text
    if t.since_last_text:
        text = f"{text}; {t.since_last_text}"
    strip = [(d.strftime("%a"), n, t.day_flags_7d.get(d, brady.FLAG_NOT_STATED))
             for d, n in t.strip_7d]  # fmt: skip
    return text, strip


def _latest_row(conn, sql: str, key: str, now: datetime, col: str = "at"):
    """Newest row (by instant, then doc_id) at or before `now`; unparseable times skipped."""
    best = None
    for r in conn.execute(sql, (key,)):
        at = _parse(r[col])
        if at is None or at > now:
            continue
        rank = (at, r["doc_id"])
        if best is None or rank > best[0]:
            best = (rank, r)
    return best[1] if best else None


def _resp_text(conn, key: str, now: datetime) -> str:
    r = _latest_row(
        conn, "SELECT doc_id, at, mode FROM resp_support WHERE patient_key=? AND mode IS NOT NULL",
        key, now)  # fmt: skip
    if r is None or r["mode"] in ("", "not_stated"):
        return NOT_STATED
    return str(r["mode"]).replace("_", " ")


def _visits(conn, key: str, tz: str, now: datetime) -> list[tuple[str, str]]:
    seen = sorted(
        last_seen(conn, key, now).items(), key=lambda kv: (kv[1], kv[0]), reverse=True
    )
    return [
        (role.replace("_", " ").capitalize(), fmt_rel_day(at, now, tz))
        for role, at in seen
    ]


def _new_results_text(conn, key: str, now: datetime) -> str:
    times = [
        _parse(r["at"])
        for r in conn.execute("SELECT at FROM labs WHERE patient_key=?", (key,))
    ]
    times = [t for t in times if t is not None and t <= now]
    if not times:
        return NOT_STATED
    n = sum(1 for t in times if now - t <= NEW_RESULTS_WINDOW)
    return f"{n} new in the last 24 hours" if n else "none in the last 24 hours"


def _notable_text(conn, key: str, tz: str, now: datetime) -> str:
    r = _latest_row(
        conn, "SELECT doc_id, at, category FROM note_events WHERE patient_key=? "
        "AND category IS NOT NULL", key, now)  # fmt: skip
    if r is None:
        return NOT_STATED
    label = followups.CATEGORY_LABELS.get(
        r["category"], followups.CATEGORY_LABELS["other"]
    )
    return f"{label}, {fmt_rel_day(_parse(r['at']), now, tz)}"


def _followup_vm(i: followups.FollowUp) -> FollowUpVM:
    return FollowUpVM(
        dedupe_key=i.dedupe_key,
        label=i.label,
        category=i.category,
        source_text=FOLLOWUP_SOURCE_TEXT.get(i.source, i.source),
        reviewed=i.reviewed,
        reviewed_by_text=i.reviewed_by or "",
        quote_available=bool(i.quote),
    )


def _card(conn, p: PatientConfig, tz: str, now: datetime) -> TwinCardVM:
    today = local_today(now, tz)
    stay = conn.execute("SELECT * FROM stay WHERE patient_key=?", (p.key,)).fetchone()
    age_text, stay_text = _age_texts(p, dict(stay) if stay else None, today, tz)
    g = growth(conn, p.key, tz, today)
    weight_text, change_text, trend = _weight_texts(g)
    length_head_text, length_head_tag = _length_head(g)
    feeding_text = _feeding_text(conn, p.key, tz, now)
    brady_text, strip = _brady(conn, p.key, tz, now)
    resp_text = _resp_text(conn, p.key, now)
    notable_text = _notable_text(conn, p.key, tz, now)
    open_items = [
        i
        for i in followups.visible(followups.compute(conn, p.key, tz, now), now)
        if not i.reviewed
    ]
    tags = {
        "weight_text": _tag(g.latest),
        "weight_change_text": _tag(g.latest) if g.change_g is not None else "",
        "length_head_text": length_head_tag,
        "feeding_text": TAG_NOTE if feeding_text != NOT_STATED else "",
        "brady_text": TAG_NOTE,
        "resp_text": TAG_NOTE if resp_text != NOT_STATED else "",
        "notable_text": TAG_NOTE if notable_text != NOT_STATED else "",
    }
    return TwinCardVM(
        key=p.key,
        label=p.label,
        age_text=age_text,
        stay_text=stay_text,
        weight_text=weight_text,
        weight_change_text=change_text,
        trend=trend,
        length_head_text=length_head_text,
        feeding_text=feeding_text,
        brady_text=brady_text,
        brady_strip=strip,
        resp_text=resp_text,
        visits=_visits(conn, p.key, tz, now),
        new_results_text=_new_results_text(conn, p.key, now),
        notable_text=notable_text,
        followups=[_followup_vm(i) for i in open_items],
        tags=tags,
    )


def build_overview(conn: sqlite3.Connection, cfg: Config, now: datetime) -> OverviewVM:
    """The overview page model: run status and one card per configured twin."""
    now = aware_utc(now, NAIVE_NOW)
    updated, ok, success = _run_status(conn, cfg.timezone)
    cards = [_card(conn, p, cfg.timezone, now) for p in cfg.patients]
    return OverviewVM(
        updated_at_text=updated,
        last_run_ok=ok,
        last_success_text=success,
        followup_count=sum(len(c.followups) for c in cards),
        cards=cards,
    )


def _intake_series(conn, key: str, tz: str, now: datetime) -> list[tuple[date, float]]:
    """Total mL per local day from the notes' intake rows (the latest row of each day)."""
    best: dict[date, tuple[tuple, float]] = {}
    for r in conn.execute(
        "SELECT total_ml, at, doc_id, rowid AS rid FROM intakes "
        "WHERE patient_key=? AND total_ml IS NOT NULL AND at IS NOT NULL", (key,)):  # fmt: skip
        at = _parse(r["at"])
        if at is None or at > now:
            continue
        day, rank = local_day(at.isoformat(), tz), (at, r["doc_id"], r["rid"])
        if day not in best or rank > best[day][0]:
            best[day] = (rank, float(r["total_ml"]))
    return [(d, best[d][1]) for d in sorted(best)]


def _lab_baseline(conn, now: datetime) -> datetime:
    """Labs first seen after this are new: the sync before the latest successful one."""
    finished = []
    for r in conn.execute(
        "SELECT finished_at FROM sync_runs WHERE status='ok' AND finished_at IS NOT NULL"
    ):
        t = _parse(r["finished_at"])
        if t is not None and t <= now:
            finished.append(t)
    finished.sort(reverse=True)
    return finished[1] if len(finished) >= 2 else now - NEW_RESULTS_WINDOW


def _lab_value_text(r) -> str:
    if r["value"] is not None:
        text = _num(r["value"])
    elif r["value_text"]:
        text = str(r["value_text"])
    else:
        return NOT_STATED
    return f"{text} {r['unit']}" if r["unit"] else text


def _labs(conn, key: str, tz: str, now: datetime) -> list[LabVM]:
    """Latest result of each test, new ones first, then flagged, then newest."""
    baseline = _lab_baseline(conn, now)
    groups: dict[str, list[tuple[datetime, sqlite3.Row]]] = {}
    for r in conn.execute("SELECT * FROM labs WHERE patient_key=?", (key,)):
        at = _parse(r["at"])
        if at is None or at > now:
            continue
        groups.setdefault(r["code"] or r["name"] or "?", []).append((at, r))
    ranked = []
    for rows in groups.values():
        rows.sort(key=lambda x: (x[0], x[1]["resource_id"] or ""))
        at, r = rows[-1]
        seen = _parse(r["first_seen"])
        flag = r["flag"] or ""
        flagged = flag in LAB_FLAG_TEXT
        is_new = seen is not None and baseline < seen <= now
        trend = [float(x["value"]) for _, x in rows if x["value"] is not None][
            -LAB_TREND_POINTS:
        ]
        vm = LabVM(
            name=r["name"] or "Test",
            value_text=_lab_value_text(r),
            flag=flag,
            flag_text=LAB_FLAG_TEXT.get(flag, ""),
            flagged=flagged,
            at_local=_fmt_local(at, tz),
            is_new=is_new,
            trend=trend,
        )
        ranked.append(((not is_new, not flagged, -at.timestamp(), vm.name), vm))
    return [vm for _, vm in sorted(ranked, key=lambda x: x[0])]


def _preview(text: str) -> str:
    flat = " ".join(text.split())
    if len(flat) <= PREVIEW_CHARS:
        return flat or "no text"
    return flat[: PREVIEW_CHARS - 1].rstrip() + "\u2026"


def _version_counts(conn, key: str, doc_id: str | None = None) -> dict[str, int]:
    sql = (
        "SELECT resource_id, COUNT(*) AS n FROM raw_resources "
        "WHERE patient_key=? AND resource_type='DocumentReference'"
    )
    args: tuple = (key,)
    if doc_id is not None:
        sql += " AND resource_id=?"
        args = (key, doc_id)
    return {
        r["resource_id"]: r["n"]
        for r in conn.execute(sql + " GROUP BY resource_id", args)
    }


def _note_vm(
    r, roles: dict[str, str], versions: dict[str, int], tz: str, full: bool
) -> NoteVM:
    written = _parse(r["written_at"])
    text = r["text"] or ""
    role = r["api_role_label"] or roles.get(r["doc_id"]) or NOT_STATED
    return NoteVM(
        doc_id=r["doc_id"],
        written_local=_fmt_local(written, tz) if written else NOT_STATED,
        type_label=r["type_label"] or "Note",
        role_label=role,
        preview=_preview(text),
        version_count=max(1, versions.get(r["doc_id"], 1)),
        text=text if full else "",
    )


def _roles(conn, key: str) -> dict[str, str]:
    return {
        r["doc_id"]: r["role"].replace("_", " ").capitalize()
        for r in conn.execute(
            "SELECT doc_id, role FROM visits WHERE patient_key=? AND role IS NOT NULL "
            "AND role NOT IN ('', 'other', 'not_stated') ORDER BY rowid",
            (key,),
        )
    }


def _notes(conn, key: str, tz: str, now: datetime) -> list[NoteVM]:
    roles, versions = _roles(conn, key), _version_counts(conn, key)
    ranked = []
    for r in conn.execute("SELECT * FROM notes WHERE patient_key=?", (key,)):
        written = _parse(r["written_at"])
        if written is not None and written > now:
            continue
        ranked.append(((written or datetime.min.replace(tzinfo=UTC), r["doc_id"]), r))
    ranked.sort(key=lambda x: x[0], reverse=True)
    return [_note_vm(r, roles, versions, tz, full=False) for _, r in ranked]


def build_note(
    conn: sqlite3.Connection, key: str, doc_id: str, tz: str = DEFAULT_TIMEZONE
) -> NoteVM | None:
    """One note with its full text, or None when it is not this patient's."""
    r = conn.execute(
        "SELECT * FROM notes WHERE patient_key=? AND doc_id=?", (key, doc_id)
    ).fetchone()
    if r is None:
        return None
    return _note_vm(
        r, _roles(conn, key), _version_counts(conn, key, doc_id), tz, full=True
    )


def build_detail(
    conn: sqlite3.Connection, cfg: Config, key: str, now: datetime
) -> DetailVM:
    """The detail page model for one twin. Raises KeyError for a key not in the config."""
    p = next((x for x in cfg.patients if x.key == key), None)
    if p is None:
        raise KeyError(key)
    now = aware_utc(now, NAIVE_NOW)
    tz = cfg.timezone
    today = local_today(now, tz)
    stay = conn.execute("SELECT * FROM stay WHERE patient_key=?", (key,)).fetchone()
    age_text, stay_text = _age_texts(p, dict(stay) if stay else None, today, tz)
    g = growth(conn, key, tz, today)
    weight_text, change_text, _ = _weight_texts(g)
    length_head_text, length_head_tag = _length_head(g)
    order, feed, intake, idfs = _feeding_parts(conn, key, now)
    brady_text, strip = _brady(conn, key, tz, now)
    counts = [n for _, n, _ in strip if n is not None]
    items = followups.visible(followups.compute(conn, key, tz, now), now)
    return DetailVM(
        header=HeaderVM(key, p.label, age_text, stay_text),
        followups=[_followup_vm(i) for i in items],
        growth=GrowthVM(
            weight=[
                (local_day(x.at, tz), x.value)
                for x in daily_points(conn, key, "weight_g", tz, today)
            ],
            length=[
                (local_day(x.at, tz), x.value)
                for x in daily_points(conn, key, "length_cm", tz, today)
            ],
            head=[
                (local_day(x.at, tz), x.value)
                for x in daily_points(conn, key, "head_cm", tz, today)
            ],
            latest_text=weight_text,
            change_text=change_text,
            length_head_text=length_head_text,
            tags={"weight": _tag(g.latest), "length_head": length_head_tag},
        ),
        feeding=FeedingVM(
            order_text=order or NOT_STATED,
            latest_feed_text=feed or NOT_STATED,
            idfs_text=idfs or NOT_STATED,
            intake_text=intake or NOT_STATED,
            intake_series=_intake_series(conn, key, tz, now),
            tag=TAG_NOTE if (order or feed or intake or idfs) else "",
        ),
        brady=BradyVM(
            text=brady_text,
            strip=strip,
            total_text=f"{sum(counts)} in the last 7 days" if counts else NOT_STATED,
        ),
        labs=_labs(conn, key, tz, now),
        notes=_notes(conn, key, tz, now),
    )
