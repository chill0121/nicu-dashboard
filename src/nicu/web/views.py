"""View models: plain dataclasses built from the derive layer, rendered by templates.

Pure functions over a connection. Texts that the derive layer already produces (brady
today / since-last text) are passed through, never rebuilt. Every text field is a
non-empty string ("not stated" when the notes do not say). Every query is keyed by the
patient key, so one twin's rows never reach another twin's card.
"""

import html
import re
import sqlite3
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from nicu.config import DEFAULT_TIMEZONE, Config, PatientConfig
from nicu.derive import brady, followups, glucose, growthnote, growthstd
from nicu.derive.age import age_info
from nicu.derive.feeding import feeding_card, latest_bottles
from nicu.derive.feedplan import order_minutes
from nicu.derive.growth import Point, daily_points, gain_g_per_kg_day, growth
from nicu.derive.intaketable import latest_shift
from nicu.derive.pathhome import covered_day, path_home
from nicu.derive.quotenorm import normalize_quote
from nicu.derive.timeutil import local_day
from nicu.derive.timeutil import today as local_today
from nicu.derive.visits import NAIVE_NOW, aware_utc, last_seen
from nicu.schedule import NOTICE_NO_KEY, has_notice, needs_login
from nicu.summary import store as summary_store
from nicu.web.units import fmt_lb_oz, fmt_lb_oz_words

NOT_STATED = "not stated"
NEVER = "never"
TAG_NOTE = "from note"
TAG_MEASURED = "measured"
NEW_RESULTS_WINDOW = timedelta(hours=24)  # a lab first seen within this is "new"
INTAKE_DAY_START = timedelta(hours=7)  # the unit's intake tables run 7 AM to 7 AM
FEED_INTERVAL_HOURS = 3.0  # when no order states one
INTAKE_OLD_AFTER = timedelta(hours=36)  # notes state intake about once a day
PREVIEW_CHARS = 200
QUOTE_CHARS = 140
NOTES_SHOWN = 6  # newest notes listed before the "Show older notes" fold
LAB_TREND_POINTS = 6
LAB_FLAG_RECENT = timedelta(days=7)  # a flag older than this no longer leads the list
# Specimen details some panels send as if they were results.
LAB_NOT_RESULT = re.compile(
    r"\s*(site|sample type|specimen( type| source)?|hemodilution|critical value|micro setup time|"
    r"dlvy system|collected by|patient temp(erature)?)\s*:?\s*(,.*)?", re.IGNORECASE)
LAB_FLAG_TEXT = {
    "H": "high",
    "HH": "critical high",
    "L": "low",
    "LL": "critical low",
    "A": "abnormal",
}
FOLLOWUP_SOURCE_TEXT = {
    "lab": "from labs",
    "note": "from note",
    "computed": "calculated by this page from weights",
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
    # Task 7b, additive:
    source: str = ""  # lab, note or computed
    quote_text: str = field(default="", repr=False)  # first QUOTE_CHARS of the note quote
    reviewed_at_text: str = ""
    later: bool = False  # dated more than LATER_DAYS away: listed apart, never an alert
    due_text: str = ""  # "Dec 28" or "week of Dec 28" when the quote names an upcoming date


IDFS_HISTORY = 6  # the latest score plus up to five earlier ones


@dataclass(frozen=True)
class IdfsPoint:
    """One stated IDFS entry: both parts as the notes wrote them (None when not written)."""

    readiness: int | None
    quality: int | None
    day_text: str  # "Dec 14"
    doc_id: str = ""
    time_text: str = ""  # "7 PM" (local), so two scores on one day can be told apart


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
    notable_text: str = field(repr=False)  # the note's own words: never in a log
    followups: list[FollowUpVM] = field(default_factory=list)  # open, without far-off dates
    later_followups: int = 0
    tags: dict[str, str] = field(default_factory=dict)
    # Task 6b, additive:
    has_data: bool = True  # False: nothing at all was read from the notes or flowsheet
    nothing_stated: bool = False  # weight, feeding and notable event are all "not stated"
    brady_has_data: bool = True
    brady_marks: list[tuple[str, int | None, str, str]] = field(default_factory=list)
    links: dict[str, str] = field(default_factory=dict)  # tag name -> source note doc id
    idfs_present: bool = False
    # Design round 4, additive: IDFS history (oldest first, latest last) and the feeding text
    # without the IDFS clause (the card shows the score in its own block).
    idfs_history: list[IdfsPoint] = field(default_factory=list)
    feeding_main_text: str = ""
    # Design round 2, additive: the glanceable tiles.
    weight_lboz: str = ""  # the same weight as "6 lb 15 oz" ("" when not stated)
    weight_lboz_words: str = ""  # "6 pounds 15 ounces", for screen readers
    weight_delta_text: str = ""  # "20 g" or "no change" or "" (the arrow is drawn from weight_delta_dir)
    weight_delta_words: str = ""  # same, for screen readers: "up 20 g since the last weight"
    weight_when_text: str = ""  # "weighed today · Tue 3:00 PM"; for a note value "in a note ..."
    weight_delta_dir: str = ""  # "up", "down", "flat" or ""
    brady_today_text: str = ""
    brady_24h_text: str = ""
    feed_tile_value: str = ""  # intake in the last 24 h, else the last feed, else "not stated"
    feed_tile_sub: str = ""
    feed_tile_bottles: str = ""  # "bottles 58 mL (22, 7, 7, 22)"
    feed_tile_per_feed: str = ""  # average per feed when the value is a 24 h total
    resp_when_text: str = ""  # "note yesterday · Mon 10:30 AM": the note resp_text is from
    # Design round 3, additive: one plain brady wording for tiles and card.
    brady_value: str = ""  # "2 events", "None reported", "Not in notes today", ...
    brady_sub: str = ""  # "last 24 h: ..." or ""
    brady_help: str = ""  # "needed help" when an event of today did
    brady_partial: bool = False  # a none that covers part of the day only: show the qualifier
    # Design round 6, additive: the day counter ("Day 19") and corrected age spelled out.
    day_text: str = ""
    corrected_text: str = ""
    # Overview context (2026-12-23), additive: which hours, day or note each number is from.
    weight_delta_since: str = ""  # "since Tue"
    share_marks: list = field(default_factory=list)  # (day, percent or None, title), oldest first
    mouth_value: str = ""  # "42%": the newest day's share by mouth, leading the tile
    mouth_sub: str = ""  # its hours and the comparison
    feed_tile_oral: str = ""  # "30% by mouth", of the total shown beside it
    growth_row_text: str = ""  # "length 41 cm, head 29 cm · Dec 20"
    feeding_row_text: str = ""  # the order and the feeding scores, each with its date
    brady_row_text: str = ""  # the last 7 days in words
    resp_row_text: str = ""
    visits_row_text: str = ""  # "Last: Nurse, today 6:51 AM"


RUN_NONE, RUN_OK, RUN_PARTIAL, RUN_FAILED = "none", "ok", "partial", "failed"


def nav_twins(cfg: Config) -> list[tuple[str, str]]:
    """(key, display label) for every twin, in config order: the persistent top-bar switcher."""
    return [(p.key, p.label) for p in cfg.patients]


def twin_slot(cfg: Config, key: str) -> int:
    """1-based position of a twin in the config (picks the identity colour); 0 when unknown."""
    for i, (k, _) in enumerate(nav_twins(cfg), start=1):
        if k == key:
            return i
    return 0


@dataclass(frozen=True)
class StatusVM:
    """Sync status shown on every page."""

    updated_at_text: str
    last_run_ok: bool
    last_success_text: str | None
    run_state: str = RUN_NONE  # none: no finished run; ok; partial (some twins); failed
    behind: tuple[tuple[str, str], ...] = ()  # (label, own last update) of twins the shown run missed
    login_needed: tuple[str, ...] = ()  # labels of patients whose latest sync result is auth_expired
    login_keys: tuple[str, ...] = ()  # their config keys, for the parent's command line
    key_missing: bool = False  # the last scheduled run could not read notes: no usable API key


@dataclass(frozen=True)
class PairSeries:
    """One twin's weights for the paired chart: (day of life, grams), oldest first."""

    key: str
    label: str
    slot: int  # 1-based position in the config: picks the identity colour and marker shape
    points: list[tuple[int, float]]
    dates: list[date]


@dataclass(frozen=True)
class OverviewVM:
    updated_at_text: str
    last_run_ok: bool
    last_success_text: str | None
    followup_count: int
    cards: list[TwinCardVM]
    run_state: str = RUN_NONE
    pair: list[PairSeries] = field(default_factory=list)  # design round 6: weight, both twins
    login_needed: tuple[str, ...] = ()
    login_keys: tuple[str, ...] = ()
    key_missing: bool = False
    behind: tuple[tuple[str, str], ...] = ()  # as in StatusVM


@dataclass(frozen=True)
class HeaderVM:
    key: str
    label: str
    age_text: str
    stay_text: str
    day_text: str = ""  # "Day 19": the masthead numeral
    corrected_text: str = ""  # "corrected age 32 weeks 2 days"


_GROWTH_KINDS = {"weight": "weight_g", "length": "length_cm", "head": "head_cm"}


@dataclass(frozen=True)
class PercentileVM:
    """The same measurements on two growth charts: the care team's (from the note) and ours."""

    chart: str  # the chart the care team names, "" when no note gives a percentile
    when: str
    calculated: bool
    rows: list[tuple[str, str, str]]  # (measure, care team's, calculated); "-" when unknown
    weekly: list[str]  # the care team's weight percentiles, oldest first


@dataclass(frozen=True)
class GrowthVM:
    weight: list[tuple[date, float]]
    length: list[tuple[date, float]]
    head: list[tuple[date, float]]
    latest_text: str
    change_text: str
    length_head_text: str
    tags: dict[str, str] = field(default_factory=dict)
    latest_lboz: str = ""
    latest_lboz_words: str = ""
    gain_text: str = ""  # average gain per kg over the last week
    bands: dict[str, list[growthstd.Band]] = field(default_factory=dict)  # by weight/length/head
    percentiles: PercentileVM | None = None
    babies: str = ""  # "boys" or "girls" when the growth standard is drawn


@dataclass(frozen=True)
class FeedingVM:
    order_text: str
    latest_feed_text: str
    idfs_text: str
    intake_text: str
    intake_series: list[tuple[date, float]]
    tag: str = ""
    intake_marks: list[tuple[str, int | None, str, str]] = field(default_factory=list)
    intake_caption: str = ""
    idfs_present: bool = False
    idfs_history: list[IdfsPoint] = field(default_factory=list)


@dataclass(frozen=True)
class BradyVM:
    text: str
    strip: list[tuple[str, int | None, str]]
    total_text: str
    marks: list[tuple[str, int | None, str, str]] = field(default_factory=list)
    has_data: bool = True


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
    when_text: str = ""  # relative and absolute time together
    trend_caption: str = ""
    range_text: str = ""
    leads: bool = True  # new, or flagged in the last week: shown before the fold


@dataclass(frozen=True)
class NoteVM:
    doc_id: str
    written_local: str
    type_label: str
    role_label: str
    preview: str
    version_count: int
    text: str = ""
    older_id: str = ""  # previous note by time, same twin
    older_text: str = ""
    newer_id: str = ""
    newer_text: str = ""


@dataclass(frozen=True)
class SourceLinkVM:
    label: str
    href: str


@dataclass(frozen=True)
class SummaryItemVM:
    text: str
    sources: list[SourceLinkVM]


SUMMARY_VISIBLE_ITEMS = 4


@dataclass(frozen=True)
class SummaryVM:
    through_text: str
    generated_text: str
    sections: list[tuple[str, list[SummaryItemVM]]]
    stale: bool
    none_yet: bool
    last_attempt_failed: bool
    folded: frozenset[str] = frozenset()  # section titles that sit in a closed-on-phones fold


@dataclass(frozen=True)
class PhotoVM:
    id: str
    day: int  # position of its day among the days with photos
    when: str  # "Dec 14"
    age: str  # "12 days old"
    corrected: str  # "corrected age 34w 5d"


@dataclass(frozen=True)
class StepVM:
    """One "Path home" row: what the notes last said, and which note said it."""

    label: str
    value: str
    sub: str = ""


@dataclass(frozen=True)
class GlucoseVM:
    """The blood sugar section: the latest reading, the last two weeks as a chart, all as a table."""

    latest_text: str
    latest_flag: str  # "flagged low", "flagged high" or ""
    when_text: str
    count_text: str
    range_text: str
    chart: list[tuple[date, float, float, str, str]]
    changes: list[tuple[date, str]]
    ref: tuple[float | None, float | None]
    start: date
    end: date
    table: list[tuple[str, str, str]]  # (when, value, flag), newest first


GLUCOSE_DAYS = 14


@dataclass(frozen=True)
class DetailVM:
    header: HeaderVM
    followups: list[FollowUpVM]
    growth: GrowthVM
    feeding: FeedingVM
    brady: BradyVM
    labs: list[LabVM]
    notes: list[NoteVM]
    summary: SummaryVM | None = None
    unreviewed_followups: int = 0
    has_data: bool = True  # False: nothing at all was read from the notes or flowsheet
    notes_shown: int = NOTES_SHOWN
    card: TwinCardVM | None = None  # the same facts the overview tile shows
    steps: list[StepVM] = field(default_factory=list)  # "Path home"; empty before any data
    glucose: GlucoseVM | None = None  # None: no blood sugar result at all


def fmt_weight(grams: float | None) -> str:
    return NOT_STATED if grams is None else f"{grams:,.0f} g"


def fmt_rel_day(at: datetime, now: datetime, tz: str) -> str:
    """today / yesterday / N days ago, by local calendar days in `tz`."""
    n = (local_today(now, tz) - local_day(at.isoformat(), tz)).days
    if n <= 0:
        return "today"
    return "yesterday" if n == 1 else f"{n} days ago"


def _when_short(at: datetime, now: datetime, tz: str) -> str:
    """"today 6:51 AM", "yesterday 6:51 AM", else "Dec 20, 6:51 AM": for the overview's small lines."""
    here = at.astimezone(ZoneInfo(tz))
    days = (local_today(now, tz) - here.date()).days
    day = {0: "today", 1: "yesterday"}.get(days, f"{here:%b} {here.day},")
    return f"{day} {here:%-I:%M %p}"


def _abs_time(dt: datetime, tz: str) -> str:
    return f"{dt.astimezone(ZoneInfo(tz)):%a %-I:%M %p}"


def fmt_when(at: datetime, now: datetime, tz: str) -> str:
    """Relative day and absolute time together: "2 days ago · Mon 5:30 AM"."""
    return f"{fmt_rel_day(at, now, tz)} · {_abs_time(at, tz)}"


def fmt_ago(at: datetime, now: datetime, tz: str) -> str:
    """Hours for the last day, else days, with the absolute time."""
    delta = now - at
    if timedelta(0) <= delta < timedelta(hours=1):
        rel = "less than 1 h ago"
    elif timedelta(0) <= delta < timedelta(hours=24):
        rel = f"{int(delta.total_seconds() // 3600)} h ago"
    else:
        rel = fmt_rel_day(at, now, tz)
    return f"{rel} · {_abs_time(at, tz)}"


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


def _note_tag(point: Point | None) -> str:
    """Tag for the cards: only note-derived values carry one."""
    return TAG_NOTE if point is not None and point.source != "api" else ""


def _num(x: float) -> str:
    return f"{x:g}"


def _run_status(
    conn: sqlite3.Connection, tz: str, now: datetime
) -> tuple[str, bool, str | None, str]:
    """(updated_at_text, last_run_ok, last_success_text, run_state) from finished sync runs."""
    latest = conn.execute(
        "SELECT status FROM sync_runs WHERE finished_at IS NOT NULL "
        "ORDER BY finished_at DESC, id DESC LIMIT 1"
    ).fetchone()
    ok = conn.execute(
        "SELECT finished_at FROM sync_runs WHERE status IN ('ok','partial') "
        "AND trigger='pipeline' AND finished_at IS NOT NULL "
        "ORDER BY finished_at DESC, id DESC LIMIT 1"
    ).fetchone()
    when = _parse(ok["finished_at"]) if ok else None
    success = _fmt_local(when, tz) if when else None
    updated = fmt_ago(when, now, tz) if when else NEVER
    if latest is None:
        state = RUN_NONE
    else:
        state = {"ok": RUN_OK, "partial": RUN_PARTIAL}.get(latest["status"], RUN_FAILED)
    return updated, state == RUN_OK, success, state


def _behind(conn: sqlite3.Connection, cfg: Config, now: datetime) -> tuple[tuple[str, str], ...]:
    """(label, own last update) of every twin the newest successful pipeline run missed."""
    good = conn.execute(
        "SELECT id, status, finished_at FROM sync_runs WHERE status IN ('ok','partial') "
        "AND trigger='pipeline' AND finished_at IS NOT NULL ORDER BY finished_at DESC, id DESC"
    ).fetchall()
    if not good or good[0]["status"] == "ok":
        return ()
    updated: dict[int, set[str]] = {}
    for r in conn.execute("SELECT run_id, patient_key FROM sync_patient_results WHERE status='ok'"):
        updated.setdefault(r["run_id"], set()).add(r["patient_key"])
    out = []
    for p in cfg.patients:
        last = next((r for r in good if r["status"] == "ok" or p.key in updated.get(r["id"], ())), None)
        if last is not good[0]:
            when = _parse(last["finished_at"]) if last else None
            out.append((p.label, fmt_ago(when, now, cfg.timezone) if when else NEVER))
    return tuple(out)


def login_needed(conn: sqlite3.Connection, cfg: Config) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(labels, keys) from the config of patients whose newest sync result is auth_expired."""
    try:
        waiting = [p for p in cfg.patients if needs_login(conn, p.key)]
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        return (), ()
    return tuple(p.label for p in waiting), tuple(p.key for p in waiting)


def build_status(conn: sqlite3.Connection, cfg: Config, now: datetime) -> StatusVM:
    """Sync status for any page."""
    now = aware_utc(now, NAIVE_NOW)
    try:
        updated, ok, success, state = _run_status(conn, cfg.timezone, now)
        behind = _behind(conn, cfg, now)
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
        return StatusVM(NEVER, False, None, RUN_NONE)
    labels, keys = login_needed(conn, cfg)
    return StatusVM(updated, ok, success, state, behind, labels, keys, has_notice(conn, NOTICE_NO_KEY))


def _age_texts(
    p: PatientConfig, stay: dict | None, today: date, tz: str
) -> tuple[str, str]:
    info = age_info(p, stay, today, tz=tz)
    age = f"Day {info.day_of_life}, corrected {info.corrected_weeks}w{info.corrected_days}d"
    if info.stay_days is None:
        return age, NOT_STATED
    return age, f"{info.stay_days} day{'' if info.stay_days == 1 else 's'} in NICU"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _day_corrected(p: PatientConfig, today: date) -> tuple[str, str]:
    """("Day 19", "corrected age 32 weeks 2 days"): days lived and corrected age, nothing ahead."""
    info = age_info(p, None, today)
    return (
        f"Day {info.day_of_life}",
        f"corrected age {_plural(info.corrected_weeks, 'week')} {_plural(info.corrected_days, 'day')}",
    )


def _weight_texts(g) -> tuple[str, str, list[float]]:
    if g.latest is None:
        return NOT_STATED, NOT_STATED, []
    if g.change_g is None:
        change = NOT_STATED
    elif round(g.change_g) == 0:
        change = "No change since the last weight"
    else:
        grams = f"{abs(g.change_g):,.0f}"
        if g.change_g < 0:
            change = f"Down {grams} g since the last weight"
        else:
            change = f"Up {grams} g since the last weight"
    return fmt_weight(g.latest.value), change, [p.value for p in g.trend_7d]


def _weight_since(g, today: date, tz: str) -> str:
    """The day of the weight the change counts from: "since Tue", or "since Dec 9" when that is
    a week or more ago."""
    if g.previous is None or g.change_g is None:
        return ""
    day = local_day(g.previous.at, tz)
    return f"since {day:%a}" if (today - day).days < 7 else f"since {day:%b} {day.day}"


def _weight_delta(g) -> tuple[str, str, str]:
    """(short text, words for screen readers, direction) for the change since the last weight.

    Direction is "up", "down", "flat" or "" (no change known). The arrow is drawn by the template
    from the direction, so the text carries only the number.
    """
    if g.latest is None or g.change_g is None:
        return "", "", ""
    if round(g.change_g) == 0:
        return "no change", "no change since the last weight", "flat"
    grams = f"{abs(g.change_g):,.0f} g"
    if g.change_g < 0:
        return grams, f"down {grams} since the last weight", "down"
    return grams, f"up {grams} since the last weight", "up"


def _weight_when(g, now: datetime, tz: str) -> str:
    at = _parse(g.latest.at) if g.latest is not None else None
    if at is None:
        return ""
    return ("weighed " if g.latest.source == "api" else "in a note ") + fmt_when(at, now, tz)


def _intake_day(at: datetime, tz: str) -> date:
    """The day a 24 h intake total covers: the last one that ran 7 AM to 7 AM before the note."""
    return (at.astimezone(ZoneInfo(tz)).replace(tzinfo=None) - INTAKE_DAY_START).date() - timedelta(days=1)


def _intake_when(at_iso: str, now: datetime, tz: str) -> str:
    """The hours a 24 h intake total covers."""
    at = _parse(at_iso)
    end = _intake_day(at, tz) + timedelta(days=1)
    old = f", older note {fmt_when(at, now, tz)}" if now - at > INTAKE_OLD_AFTER else ""
    return f"24 h to 7 AM {end:%a}{old}"


def _feed_tile(conn, key: str, now: datetime, tz: str) -> tuple[str, str]:
    """(value, sub) for the feeding tile: 24 h intake first, else the latest bottles,
    else the last feed, else the order."""
    card = feeding_card(conn, key, "", now)
    n, f, o = card.intake, card.latest_feed, card.order
    if n is not None and n.total_ml is not None:
        sub = _intake_when(n.at, now, tz)
        return f"{_num(n.total_ml)} mL", sub
    b = latest_bottles(conn, key, now)
    if b is not None:  # the part taken by mouth, not a whole feed
        word = "latest bottle" if len(b.volumes) == 1 else "latest bottles"
        return _bottle_total(b), word + (f" ({_bottle_list(b)})" if _itemized(b) else "") + (
            f" \u00b7 note {_when_short(_parse(b.at), now, tz)}")
    if f is not None and f.volume_ml is not None:
        route = f" {f.route.replace('_', ' ')}" if f.route and f.route != "not_stated" else ""
        return f"{_num(f.volume_ml)} mL", f"last feed{route}"
    if o is not None and o.volume_ml is not None:
        return f"{_num(o.volume_ml)} mL", "ordered"
    return NOT_STATED, ""


def _per_feed(conn, key: str, now: datetime) -> str:
    """The 24 h intake averaged over the day's feeds; "" without a 24 h total."""
    card = feeding_card(conn, key, "", now)
    if card.intake is None or card.intake.total_ml is None:
        return ""
    hours = card.order.interval_hours if card.order else None
    if hours is None or not 1 <= hours <= 6:
        hours = FEED_INTERVAL_HOURS
    return f"about {round(card.intake.total_ml * hours / 24)} mL per feed"


def _bottle_total(b) -> str:
    return f"about {round(b.total_ml)} mL" if b.percents else f"{_num(b.total_ml)} mL"


def _bottle_list(b) -> str:
    if b.percents:
        feeds = "feeds" if len(b.percents) > 1 else "feed"
        return ", ".join(f"{_num(p)}%" for p in b.percents) + f" of {_num(b.feed_ml)} mL {feeds}"
    return ", ".join(_num(v) for v in b.volumes)


def _itemized(b) -> bool:
    return len(b.volumes) > 1 or bool(b.percents)


def _before_that(b) -> str:
    amounts = f" ({_bottle_list(b)})" if _itemized(b) else ""
    return f"the shift before {_bottle_total(b)}{amounts}"


def _of_ml(s) -> str:
    return f"{_num(s.by_mouth_ml)} of {_num(s.total_ml)} mL"


def _shift_share(s) -> str:
    return f"{_num(s.percent)}%" if s.shift is None else _of_ml(s.shift)


def _shift_note(s, now: datetime, tz: str) -> str:
    """When the shift was, and the one before it while it is still running."""
    text = f"note {fmt_when(_parse(s.at), now, tz)}"
    if s.shift is not None:
        a, b = (t.astimezone(ZoneInfo(tz)) for t in (s.shift.start, s.shift.end))
        text = (f"since {a:%-I %p}, " if s.shift.running else f"{a:%-I %p} to {b:%-I %p}, ") + text
    if s.before is not None:
        text += f"; the shift before {_of_ml(s.before)}"
    return text


def _bottle_line(conn, key: str, now: datetime, tz: str) -> str:
    """The tile's newest feeding by mouth, bottle or whole shift, with the time of its note: it is
    not part of the total above it."""
    b, s = latest_bottles(conn, key, now), latest_shift(conn, key, tz, now)
    if s is not None and (b is None or _parse(s.at) > _parse(b.at)):
        return f"Latest shift {_shift_share(s)} by mouth \u00b7 note {_when_short(_parse(s.at), now, tz)}"
    if b is None:
        return ""
    text = _bottles_short(conn, key, now)
    return f"Latest {text} \u00b7 note {_when_short(_parse(b.at), now, tz)}"


def _oral_share(conn, key: str, now: datetime, tz: str) -> str:
    """The share by mouth of the tile's 24 h total; "" when it is of another day or one shift."""
    n, oral = feeding_card(conn, key, "", now).intake, path_home(conn, key, tz, now).oral
    if n is None or n.total_ml is None or oral is None or oral.percent is None or oral.period != "24h":
        return ""
    if _intake_day(_parse(n.at), tz) != (oral.day or covered_day(oral.at, tz, oral.quote)):
        return ""
    whole = round(oral.percent)
    exact = whole in (0, 100) and whole != oral.percent  # never round up to all or down to nothing
    return f"{_num(oral.percent) if exact else whole}% by mouth"


def photo_vms(photos, patients) -> list[PhotoVM]:
    """What the pages show for each photo. No ages when the twins' own would differ."""
    days = {d: i for i, d in enumerate(sorted({p.day for p in photos}))}
    same = len({(p.birth_date, p.ga_weeks, p.ga_days) for p in patients}) == 1
    out = []
    for p in photos:
        age = corrected = ""
        if same:
            info = age_info(patients[0], None, p.day)
            n = info.day_of_life
            age = "born this day" if n == 0 else f"{n} day{'' if n == 1 else 's'} old"
            corrected = f"corrected age {info.corrected_weeks}w {info.corrected_days}d"
        out.append(PhotoVM(p.id, days[p.day], f"{p.day:%b} {p.day.day}", age, corrected))
    return out


def _about(p, day: date) -> str:
    return "about " if day in p.share_about else ""


def _share_marks(p) -> list[tuple[str, float | None, str]]:
    """The past week's share by mouth for the chart; [] until two days have one."""
    if sum(v is not None for _, v in p.share_days) < 2:
        return []
    return [(f"{d:%a}", v, f"{d:%a %b} {d.day}: " + ("not in the notes" if v is None else f"{_about(p, d)}{_num(v)}% by mouth"))
            for d, v in p.share_days]


def _mouth(p, today: date) -> tuple[str, str]:
    """(share, "24 h to 7 AM Wed \u00b7 up from 12% Mon") of the newest day; empty when it is not recent."""
    known = [(d, v) for d, v in p.share_days if v is not None]
    if not known or known[-1][0] < today - timedelta(days=3):
        return "", ""
    day, v = known[-1]
    whole = round(v)
    exact = whole in (0, 100) and whole != v  # never round up to all or down to nothing
    change = _share_change(p)
    return (f"{_about(p, day)}{_num(v) if exact else whole}%",
            f"24 h to 7 AM {day + timedelta(days=1):%a}" + (f" \u00b7 {change}" if change else ""))


def _share_change(p) -> str:
    """ "up from 12% Mon": the newest day against a week earlier, else the first day shown."""
    known = [(d, v) for d, v in p.share_days if v is not None]
    if len(known) < 2:
        return ""
    (first_day, first), (_, last) = known[0], known[-1]
    base, when = (p.share_week_ago, "a week earlier") if p.share_week_ago is not None else (first, f"{first_day:%a}")
    a, b = round(base), round(last)
    word = "the same as" if a == b else "up from" if b > a else "down from"
    return f"{word} {a}% {when}"


def _feeding_row(conn, key: str, now: datetime, tz: str, order: str) -> str:
    """The Feeding row's preview: what the tile above does not say."""
    card = feeding_card(conn, key, "", now)
    parts = []
    if order:
        parts.append(f"{order} (note {_when_short(_parse(card.order.at), now, tz)})")
    i = card.idfs
    if i is not None:
        scores = [f"{name} {v}" for name, v in (("readiness", i.readiness), ("quality", i.quality)) if v is not None]
        if scores:
            day = local_day(i.at, tz)
            parts.append(f"feeding scores: {', '.join(scores)} ({day:%b} {day.day})")
    return "; ".join(parts)


def _growth_row(g, tz: str) -> str:
    """Length and head with the day of each: they are measured about once a week."""
    found = [(name, p, local_day(p.at, tz)) for name, p in (("length", g.length), ("head", g.head)) if p is not None]
    if len({d for _, _, d in found}) == 1:
        day = found[0][2]
        return ", ".join(f"{name} {_num(p.value)} cm" for name, p, _ in found) + f" \u00b7 {day:%b} {day.day}"
    return ", ".join(f"{name} {_num(p.value)} cm ({d:%b} {d.day})" for name, p, d in found)


def _bottles_short(conn, key: str, now: datetime) -> str:
    b = latest_bottles(conn, key, now)
    if b is None:
        return ""
    word = "bottle" if len(b.volumes) == 1 else "bottles"
    return f"{word} {_bottle_total(b)}" + (f" ({_bottle_list(b)})" if _itemized(b) else "")


def _length_head(g) -> tuple[str, str]:
    parts = []
    if g.length is not None:
        parts.append(f"length {_num(g.length.value)} cm")
    if g.head is not None:
        parts.append(f"head {_num(g.head.value)} cm")
    points = [p for p in (g.length, g.head) if p is not None]
    tags = {_tag(p) for p in points}
    return ", ".join(parts) or NOT_STATED, tags.pop() if len(tags) == 1 else ""


def _feeding_parts(conn, key: str, now: datetime, tz: str) -> tuple[str, str, str, str]:
    """(order, latest feed, intake, IDFS) texts; "" for a part the notes do not state."""
    return _feeding_parts_doc(conn, key, now, tz)[:4]


def _feeding_parts_doc(conn, key: str, now: datetime, tz: str) -> tuple[str, str, str, str, str]:
    """Like _feeding_parts, plus the doc id of the newest source note ("" if none)."""
    card = feeding_card(conn, key, "", now)
    newest = None
    for part in (card.order, card.latest_feed, card.intake, card.idfs):
        at = _parse(part.at) if part is not None else None
        if at is not None and (newest is None or (at, part.doc_id) > newest[0]):
            newest = ((at, part.doc_id), part.doc_id)
    order = feed = intake = idfs = ""
    o = card.order
    if o is not None:
        bits = []
        if o.volume_ml is not None:
            vol = f"{_num(o.volume_ml)} mL"
            if o.duration_min is not None:
                plan = order_minutes(conn, key, tz, now, o.doc_id, o.duration_min)
                if plan is None:
                    vol += f" over {_num(o.duration_min)} min"
                else:
                    vol += (f" over {_num(plan.minutes)} min (plan {plan.day:%b} {plan.day.day}; "
                            f"the order still says {_num(o.duration_min)})")
            bits.append(vol)
        if o.route and o.route != "not_stated":
            bits.append(o.route.replace("_", " "))
        if o.cal_per_oz is not None:
            bits.append(f"{_num(o.cal_per_oz)} cal/oz")
        order = "ordered " + (", ".join(bits) if bits else "(details not stated)")
    f = card.latest_feed
    b = latest_bottles(conn, key, now, tz)
    if b is not None:
        feed = f"{_bottles_short(conn, key, now)}, note {fmt_when(_parse(b.at), now, tz)}"
        if b.earlier is not None:
            feed += f"; {_before_that(b.earlier)}"
    elif f is not None and f.volume_ml is not None:
        feed = f"last feed {_num(f.volume_ml)} mL"
        if f.duration_min is not None:
            feed += f" over {_num(f.duration_min)} min"
        if f.route and f.route != "not_stated":
            feed += f", {f.route.replace('_', ' ')}"
    s = latest_shift(conn, key, tz, now)
    if s is not None:
        shift = f"latest shift {_shift_share(s)} by mouth, {_shift_note(s, now, tz)}"
        feed = f"{feed}; {shift}" if feed else shift
    n = card.intake
    if n is not None and n.total_ml is not None:
        intake = f"intake {_num(n.total_ml)} mL"
        if n.ml_per_kg is not None:
            intake += f" ({_num(n.ml_per_kg)} mL/kg/day)"
        intake += f", {_intake_when(n.at, now, tz)}"
    i = card.idfs
    if i is not None and (i.readiness is not None or i.quality is not None):
        scores = []
        if i.readiness is not None:
            scores.append(f"readiness {i.readiness}")
        if i.quality is not None:
            scores.append(f"quality {i.quality}")
        idfs = "Feeding-skills score (IDFS): " + ", ".join(scores)
    return order, feed, intake, idfs, (newest[1] if newest else "")


def _idfs_history(conn, key: str, tz: str, now: datetime, limit: int = IDFS_HISTORY) -> list[IdfsPoint]:
    """The last `limit` IDFS entries written at or before `now`, oldest first (latest last)."""
    rows = []
    for r in conn.execute(
        "SELECT readiness, quality, at, doc_id, rowid AS _rowid FROM idfs_scores "
        "WHERE patient_key=? AND at IS NOT NULL AND (readiness IS NOT NULL OR quality IS NOT NULL)",
        (key,),
    ):
        at = _parse(r["at"])
        if at is not None and at <= now:
            rows.append(((at, r["doc_id"], r["_rowid"]), r))
    rows.sort(key=lambda x: x[0])
    out = []
    for _, r in rows[-limit:]:
        day = local_day(r["at"], tz)
        at = _parse(r["at"]).astimezone(ZoneInfo(tz))
        out.append(
            IdfsPoint(r["readiness"], r["quality"], f"{day:%b} {day.day}", r["doc_id"], f"{at:%-I %p}")
        )
    return out


def _feeding_text(conn, key: str, tz: str, now: datetime) -> str:
    order, feed, intake, idfs = _feeding_parts(conn, key, now, tz)
    return "; ".join(p for p in (order, feed, intake, idfs) if p) or NOT_STATED


BRADY_TITLES = {
    brady.FLAG_NONE: "none reported",
    brady.FLAG_SOME: "events noted, count not stated",
    brady.FLAG_NONE_PARTIAL: "none reported for part of the day",
    brady.FLAG_STANDING: brady.TEXT_STANDING,
}
_SINCE_UNIT = re.compile(r"\d+ (min|h|d)")


BRADY_NOT_TODAY = "No count in today's notes"
LATER_OCCASIONAL = "later notes mention occasional events"
BRADY_NOT_YET = "Not in notes yet"
BRADY_PARTIAL_VALUE = "None noted"
_SEVEN_TO_SEVEN = re.compile(r"\b7\s*am?\s*(?:-|to)\s*7\s*am?\b", re.IGNORECASE)
_CARRY_ON = re.compile(r"(?:continues?|remains?)\b")  # a plan or state that goes on, not an event
OVERNIGHT = "overnight shift, 7 PM to 7 AM"


def brady_display(t, has_data: bool, today_date: date | None = None) -> tuple[str, str, bool]:
    """(value, second line, partial) for the brady tiles: one plain phrase, one qualifier.

    "none reported" is shown as such only when the notes cover the whole day; a none for part
    The second line names the hours the value covers, or the last event when today has none.
    of the day reads "None noted" and sets `partial` (the page then adds the one tag
    "from notes"). Nothing stated reads "Not in notes", never as none.
    """
    if not has_data:
        return BRADY_NOT_YET, "", False
    today, day = t.today_text, t.last_24h_text
    partial = brady.TEXT_NONE_PARTIAL in (today, day)
    if today == brady.TEXT_NONE_PARTIAL:
        value = BRADY_PARTIAL_VALUE
    elif today == brady.TEXT_NONE:
        value = "None reported"
    elif today == brady.TEXT_NOT_STATED:
        value = BRADY_NOT_TODAY
    elif _at_least(t):
        value = f"At least {today}"  # another event that day has no count
    else:
        value = today[0].upper() + today[1:]  # "2 events", "Events noted, count not stated"
    window = OVERNIGHT if t.today_overnight else "part of today" if today == brady.TEXT_NONE_PARTIAL else "today"
    sub = ""
    if day not in (brady.TEXT_NOT_STATED, today):
        sub = "last 24 h: " + (BRADY_PARTIAL_VALUE.lower() if day == brady.TEXT_NONE_PARTIAL else day)
    if value != BRADY_NOT_TODAY:
        sub = window + (f" \u00b7 {sub}" if sub else "")
    elif today_date is not None and t.last_event_date is not None:
        n = (today_date - t.last_event_date).days
        last = f"last event: { {0: 'today', 1: 'yesterday'}.get(n, f'{n} days ago')}"
        if t.standing_since_last:
            last += f" ({LATER_OCCASIONAL})"
        sub = last + (f" \u00b7 {sub}" if sub else "")
    return value, sub, partial


def _at_least(t) -> bool:
    """Today has a count and also an event without one, so the count is a minimum."""
    return bool(t.today_count) and max(t.day_flags_7d, default=None) in t.uncounted_7d


def _brady_help(t) -> str:
    if max(t.day_flags_7d, default=None) not in t.helped_7d:
        return ""
    return "needed help" if t.today_count == 1 else "at least 1 needed help"


def _days(n: int, word: str = "") -> str:
    return f"{n} {word}day{'' if n == 1 else 's'}"


def _brady_week(t) -> str:
    """The week in one or two sentences. Days whose notes give no number are never left out."""
    counted = {d: n for d, n in t.strip_7d if n is not None}
    total = sum(counted.values())
    more = len(t.uncounted_7d - set(counted))
    text = ""
    if total:
        at_least = "at least " if t.uncounted_7d else ""
        text = f"Last 7 days: {at_least}{total} event{'' if total == 1 else 's'}"
        if more:
            text += f", plus events without a count on {_days(more, 'other ')}"
    elif more:
        text = f"Last 7 days: events without a count on {_days(more)}"
    elif counted:
        text = f"Last 7 days: none reported on {_days(len(counted))}"
    if not text:
        return NOT_STATED
    return f"{text}." + (f" Help was needed on {_days(len(t.helped_7d))}." if t.helped_7d else "")


def _brady(conn, key: str, tz: str, now: datetime):
    text, strip, _, _ = _brady_full(conn, key, tz, now)
    return text, strip


def _brady_full(conn, key: str, tz: str, now: datetime):
    """(text, strip, marks, has_data); text reads "Events today: X. Last event: Y"."""
    t = brady.tracker(conn, key, tz, now)
    today = {
        brady.TEXT_NOT_STATED: "not in the notes",
        brady.TEXT_NONE_PARTIAL: BRADY_PARTIAL_VALUE.lower(),  # the page adds the one tag
    }.get(t.today_text, t.today_text)
    if _at_least(t):
        today = f"at least {today}"
    if t.today_overnight:
        today += ", overnight shift (7 PM to 7 AM)"
    needed = _brady_help(t)
    text = f"Events today: {today}" + (f", {needed}" if needed else "")
    if t.since_last_text:
        since = t.since_last_text
        if _SINCE_UNIT.fullmatch(since):
            since += " ago"  # the tracker's number, unchanged
        if t.last_event_at is not None and t.time_stated:
            since += f" \u00b7 {_abs_time(t.last_event_at, tz)}"
        text += f". Last event: {since.removeprefix('last recorded ')}"
        if t.standing_since_last:
            text += f" ({LATER_OCCASIONAL})"
    strip = [(d.strftime("%a"), n, t.day_flags_7d.get(d, brady.FLAG_NOT_STATED))
             for d, n in t.strip_7d]  # fmt: skip
    marks = []
    for (d, n), (label, _, flag) in zip(t.strip_7d, strip, strict=True):
        day = d.strftime("%A")
        if flag == brady.FLAG_COUNT and n is not None:
            least = d in t.uncounted_7d
            title = f"{day}: {'at least ' if least else ''}{n} event{'' if n == 1 else 's'}"
            kind = "count-plus" if least else "count"
            if d in t.helped_7d:
                kind, title = kind + "-help", title + ", help needed"
            marks.append((label, n, kind, title))
        elif flag == brady.FLAG_SOME:
            helped = d in t.helped_7d
            marks.append((label, 1, "some-help" if helped else "some",
                          f"{day}: {BRADY_TITLES[flag]}" + (", help needed" if helped else "")))
        elif flag == brady.FLAG_NONE:
            marks.append((label, 0, "none", f"{day}: none reported"))
        elif d in t.unclear_7d:
            marks.append((label, None, "unknown", f"{day}: events noted over an unclear period"))
        elif flag == brady.FLAG_NOT_STATED:
            marks.append((label, None, "blank", f"{day}: not in the notes"))
        else:
            marks.append((label, None, "unknown", f"{day}: " + BRADY_TITLES.get(flag, NOT_STATED)))
    has_data = (
        t.today_text != brady.TEXT_NOT_STATED
        or bool(t.since_last_text)
        or any(f != brady.FLAG_NOT_STATED for _, _, f in strip)
    )
    return text, strip, marks, has_data


def _brady_doc(conn, key: str, now: datetime) -> str:
    r = _latest_row(conn, "SELECT doc_id, at FROM brady_events WHERE patient_key=?", key, now)
    return r["doc_id"] if r else ""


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


def _resp_note(conn, key: str, now: datetime):
    return _latest_row(
        conn, "SELECT doc_id, at, mode FROM resp_support WHERE patient_key=? AND mode IS NOT NULL",
        key, now)  # fmt: skip


def _resp_when_short(conn, key: str, now: datetime, tz: str) -> str:
    return f"note {_when_short(_parse(_resp_note(conn, key, now)['at']), now, tz)}"


def _resp(conn, key: str, now: datetime, tz: str) -> tuple[str, str]:
    """(support, which note it is from) from the newest note that states a mode."""
    r = _resp_note(conn, key, now)
    if r is None or r["mode"] in ("", "not_stated"):
        return NOT_STATED, ""
    return str(r["mode"]).replace("_", " "), f"note {fmt_when(_parse(r['at']), now, tz)}"


def _visits(conn, key: str, tz: str, now: datetime) -> list[tuple[str, str]]:
    seen = sorted(
        last_seen(conn, key, now).items(), key=lambda kv: (kv[1], kv[0]), reverse=True
    )
    return [
        (role.replace("_", " ").capitalize(), fmt_when(at, now, tz))
        for role, at in seen
    ]


def _new_results_text(conn, key: str, tz: str, now: datetime) -> str:
    """Same definition as the detail page: labs first seen in the last 24 hours."""
    labs = _labs(conn, key, tz, now)
    if not labs:
        return NOT_STATED
    n = sum(1 for x in labs if x.is_new)
    return f"{n} new in the last 24 h" if n else "none new in the last 24 h"


def _notable_text(conn, key: str, tz: str, now: datetime) -> str:
    return _notable(conn, key, tz, now)[0]


def _notable(conn, key: str, tz: str, now: datetime) -> tuple[str, str]:
    """The newest notable statement, in the note's words: a category alone ("New diagnosis
    mentioned") would alarm without informing. Doctors' notes repeat the same lines for days, so
    only a line no earlier note has counts, and a diagnosis only until its author's next note
    drops it."""
    events = []
    for e in conn.execute(
        "SELECT e.doc_id, e.at, e.quote, e.category, v.role FROM note_events e "
        "LEFT JOIN visits v USING (patient_key, doc_id) WHERE patient_key=? AND category IS NOT NULL "
        "AND TRIM(COALESCE(quote,''))<>'' ORDER BY e.rowid", (key,)):  # fmt: skip
        at = _parse(e["at"])
        if at is not None and at <= now:
            events.append((at, normalize_quote(e["quote"]), e))
    notes = [
        (_parse(n["written_at"]), n["role"], normalize_quote(html.unescape(n["text"] or "")))
        for n in conn.execute(
            "SELECT n.written_at, n.text, v.role FROM notes n LEFT JOIN visits v USING (patient_key, doc_id) "
            "WHERE patient_key=?", (key,))
    ] if events else []  # fmt: skip

    def is_news(at: datetime, words: str, e) -> bool:
        if _CARRY_ON.match(words):
            return False
        if any(a < at and w == words for a, w, _ in events):
            return False
        if any(a is not None and a < at and words in text for a, _, text in notes):
            return False
        return e["category"] != "new_diagnosis" or not any(
            a is not None and at < a <= now and role == e["role"] and words not in text for a, role, text in notes)

    r = next((e for at, words, e in sorted(events, key=lambda x: (x[0], x[2]["doc_id"]), reverse=True)
              if is_news(at, words, e)), None)
    if r is None:
        return NOT_STATED, ""
    return f"{_quote_text(r['quote']).rstrip('.')}, {fmt_when(_parse(r['at']), now, tz)}", r["doc_id"]


def _quote_text(quote: str | None) -> str:
    flat = " ".join((quote or "").split())
    if len(flat) <= QUOTE_CHARS:
        return flat
    return flat[:QUOTE_CHARS].rstrip() + "\u2026"


LATER_DAYS = 14


def _is_later(i: followups.FollowUp, today: date) -> bool:
    return i.due is not None and (i.due.day - today).days > LATER_DAYS


def _due_text(due, today: date) -> str:
    if due is None or due.last_day < today:
        return ""
    text = f"{due.day:%b} {due.day.day}" + (f", {due.day.year}" if due.day.year != today.year else "")
    return text if due.last_day == due.day else f"week of {text}"


def _followup_vm(
    i: followups.FollowUp, tz: str = DEFAULT_TIMEZONE, now: datetime | None = None
) -> FollowUpVM:
    reviewed_at = _parse(i.reviewed_at) if i.reviewed else None
    return FollowUpVM(
        dedupe_key=i.dedupe_key,
        label=i.label,
        category=i.category,
        source_text=FOLLOWUP_SOURCE_TEXT.get(i.source, i.source),
        reviewed=i.reviewed,
        reviewed_by_text=i.reviewed_by or "",
        quote_available=bool(i.quote),
        source=i.source,
        quote_text=_quote_text(i.quote) if i.source == "note" else "",
        reviewed_at_text=fmt_ago(reviewed_at, now, tz) if reviewed_at and now else "",
        due_text=_due_text(i.due, local_today(now, tz)) if now else "",
        later=bool(now) and _is_later(i, local_today(now, tz)),
    )


def _card(conn, p: PatientConfig, tz: str, now: datetime) -> TwinCardVM:
    today = local_today(now, tz)
    stay = conn.execute("SELECT * FROM stay WHERE patient_key=?", (p.key,)).fetchone()
    age_text, stay_text = _age_texts(p, dict(stay) if stay else None, today, tz)
    g = growth(conn, p.key, tz, today)
    weight_text, change_text, trend = _weight_texts(g)
    length_head_text, length_head_tag = _length_head(g)
    order, feed, intake, idfs, feeding_doc = _feeding_parts_doc(conn, p.key, now, tz)
    feeding_text = "; ".join(x for x in (order, feed, intake, idfs) if x) or NOT_STATED
    feeding_main = "; ".join(x for x in (order, feed, intake) if x)
    idfs_history = _idfs_history(conn, p.key, tz, now) if idfs else []
    brady_text, strip, marks, brady_has_data = _brady_full(conn, p.key, tz, now)
    bt = brady.tracker(conn, p.key, tz, now)
    b_value, b_sub, b_partial = brady_display(bt, brady_has_data, today)
    delta_text, delta_words, delta_dir = _weight_delta(g)
    since = _weight_since(g, today, tz)
    seen = max(last_seen(conn, p.key, now).items(), key=lambda kv: (kv[1], kv[0]), default=None)
    week = _brady_week(bt)
    mouth_value, mouth_sub = _mouth(path_home(conn, p.key, tz, now), local_today(now, tz))
    feed_value, feed_sub = _feed_tile(conn, p.key, now, tz)
    resp_text, resp_when = _resp(conn, p.key, now, tz)
    notable_text, notable_doc = _notable(conn, p.key, tz, now)
    visits = _visits(conn, p.key, tz, now)
    new_results = _new_results_text(conn, p.key, tz, now)
    open_items = [
        i
        for i in followups.visible(followups.compute(conn, p.key, tz, now), now)
        if not i.reviewed
    ]
    later = [i for i in open_items if _is_later(i, today)]
    open_items = [i for i in open_items if i not in later]
    tags = {
        "weight_text": _note_tag(g.latest),
        "weight_change_text": _note_tag(g.latest) if g.change_g is not None else "",
        "length_head_text": "" if length_head_tag == TAG_MEASURED else length_head_tag,
        "feeding_text": TAG_NOTE if feeding_text != NOT_STATED else "",
        "brady_text": brady.SOURCE_NOTE if brady_has_data and b_partial else "",
        "resp_text": TAG_NOTE if resp_text != NOT_STATED else "",
        "notable_text": TAG_NOTE if notable_text != NOT_STATED else "",
    }
    brady_doc = _brady_doc(conn, p.key, now) if brady_has_data else ""
    links = {
        name: doc
        for name, doc in (
            ("feeding_text", feeding_doc),
            ("brady_text", brady_doc),
            ("notable_text", notable_doc),
        )
        if doc and tags[name]
    }
    nothing_stated = all(x == NOT_STATED for x in (weight_text, feeding_text, notable_text))
    has_data = bool(
        weight_text != NOT_STATED
        or length_head_text != NOT_STATED
        or feeding_text != NOT_STATED
        or notable_text != NOT_STATED
        or resp_text != NOT_STATED
        or new_results != NOT_STATED
        or visits
        or brady_has_data
    )
    day_text, corrected_text = _day_corrected(p, today)
    return TwinCardVM(
        key=p.key,
        label=p.label,
        day_text=day_text,
        corrected_text=corrected_text,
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
        resp_when_text=resp_when,
        visits=visits,
        new_results_text=new_results,
        notable_text=notable_text,
        followups=[_followup_vm(i, tz, now) for i in open_items],
        later_followups=len(later),
        tags=tags,
        has_data=has_data,
        nothing_stated=nothing_stated,
        brady_has_data=brady_has_data,
        brady_marks=marks,
        links=links,
        idfs_present=bool(idfs),
        idfs_history=idfs_history,
        feeding_main_text=feeding_main,
        weight_lboz=fmt_lb_oz(g.latest.value if g.latest else None),
        weight_lboz_words=fmt_lb_oz_words(g.latest.value if g.latest else None),
        weight_delta_text=delta_text,
        weight_delta_words=delta_words.replace("since the last weight", since) if since else delta_words,
        weight_delta_since=since if delta_text else "",
        weight_delta_dir=delta_dir,
        weight_when_text=_weight_when(g, now, tz),
        brady_today_text=bt.today_text,
        brady_24h_text=bt.last_24h_text,
        feed_tile_value=feed_value,
        feed_tile_sub=feed_sub,
        feed_tile_per_feed=_per_feed(conn, p.key, now),
        feed_tile_bottles="" if feed_sub.startswith("latest bottle") else _bottle_line(conn, p.key, now, tz),
        share_marks=_share_marks(path_home(conn, p.key, tz, now)),
        feed_tile_oral=_oral_share(conn, p.key, now, tz),
        mouth_value=mouth_value,
        mouth_sub=mouth_sub,
        growth_row_text=_growth_row(g, tz),
        feeding_row_text=_feeding_row(conn, p.key, now, tz, order),
        brady_row_text=week if week != NOT_STATED else b_value,
        resp_row_text=resp_text + (f" \u00b7 {_resp_when_short(conn, p.key, now, tz)}" if resp_when else ""),
        visits_row_text=(f"Last: {seen[0].replace('_', ' ').capitalize()}, {_when_short(seen[1], now, tz)}"
                         if seen else NOT_STATED),
        brady_value=b_value,
        brady_sub=b_sub,
        brady_partial=b_partial,
        brady_help=_brady_help(bt),
    )


def build_overview(conn: sqlite3.Connection, cfg: Config, now: datetime) -> OverviewVM:
    """The overview page model: run status and one card per configured twin."""
    now = aware_utc(now, NAIVE_NOW)
    updated, ok, success, state = _run_status(conn, cfg.timezone, now)
    cards = [_card(conn, p, cfg.timezone, now) for p in cfg.patients]
    today = local_today(now, cfg.timezone)
    pair = []
    for slot, p in enumerate(cfg.patients, start=1):
        pts = [
            (local_day(x.at, cfg.timezone), x.value)
            for x in daily_points(conn, p.key, "weight_g", cfg.timezone, today)
        ]
        pts = [(d, v) for d, v in pts if d >= p.birth_date]
        pair.append(
            PairSeries(
                p.key, p.label, slot, [((d - p.birth_date).days, v) for d, v in pts],
                [d for d, _ in pts],
            )
        )
    labels, keys = login_needed(conn, cfg)
    return OverviewVM(
        updated_at_text=updated,
        last_run_ok=ok,
        last_success_text=success,
        followup_count=sum(len(c.followups) for c in cards),
        cards=cards,
        run_state=state,
        pair=pair,
        login_needed=labels,
        login_keys=keys,
        key_missing=has_notice(conn, NOTICE_NO_KEY),
        behind=_behind(conn, cfg, now),
    )


def _intake_series(conn, key: str, tz: str, now: datetime) -> list[tuple[date, float]]:
    """Total mL per covered day (7 AM to 7 AM), from the latest intake row about each."""
    best: dict[date, tuple[tuple, float]] = {}
    for r in conn.execute(
        "SELECT total_ml, at, doc_id, rowid AS rid FROM intakes "
        "WHERE patient_key=? AND total_ml IS NOT NULL AND at IS NOT NULL", (key,)):  # fmt: skip
        at = _parse(r["at"])
        if at is None or at > now:
            continue
        day, rank = _intake_day(at, tz), (at, r["doc_id"], r["rid"])
        if day not in best or rank > best[day][0]:
            best[day] = (rank, float(r["total_ml"]))
    return [(d, best[d][1]) for d in sorted(best)]


def _lab_value_text(r) -> str:
    if r["value"] is not None:
        text = _num(r["value"])
    elif r["value_text"]:
        text = str(r["value_text"])
    else:
        return NOT_STATED
    return f"{text} {r['unit']}" if r["unit"] else text


def _range_text(r) -> str:
    lo, hi = r["ref_low"], r["ref_high"]
    unit = f" {r['unit']}" if r["unit"] else ""
    if lo is not None and hi is not None:
        return f"normal range {_num(lo)} to {_num(hi)}{unit}"
    if hi is not None:
        return f"normal range up to {_num(hi)}{unit}"
    if lo is not None:
        return f"normal range at least {_num(lo)}{unit}"
    return ""


def _labs(conn, key: str, tz: str, now: datetime) -> list[LabVM]:
    """Latest result of each test, new ones first, then flagged, then newest."""
    baseline = now - NEW_RESULTS_WINDOW
    groups: dict[str, list[tuple[datetime, sqlite3.Row]]] = {}
    for r in conn.execute("SELECT * FROM labs WHERE patient_key=?", (key,)):
        at = _parse(r["at"])
        if at is None or at > now or LAB_NOT_RESULT.fullmatch(r["name"] or ""):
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
            when_text=fmt_ago(at, now, tz),
            trend_caption=f"last {len(trend)} values" if len(trend) > 1 else "",
            range_text=_range_text(r),
            leads=is_new or (flagged and now - at <= LAB_FLAG_RECENT),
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
    vm = _note_vm(
        r, _roles(conn, key), _version_counts(conn, key, doc_id), tz, full=True
    )
    order = sorted(
        (
            (_parse(x["written_at"]) or datetime.min.replace(tzinfo=UTC), x["doc_id"], x)
            for x in conn.execute("SELECT * FROM notes WHERE patient_key=?", (key,))
        ),
        key=lambda t: (t[0], t[1]),
    )
    at = next(i for i, t in enumerate(order) if t[1] == doc_id)

    def brief(x) -> tuple[str, str]:
        n = _note_vm(x, {}, {}, tz, full=False)
        return x["doc_id"], f"{n.type_label}, {n.written_local}"

    older = brief(order[at - 1][2]) if at > 0 else ("", "")
    newer = brief(order[at + 1][2]) if at + 1 < len(order) else ("", "")
    return replace(
        vm, older_id=older[0], older_text=older[1], newer_id=newer[0], newer_text=newer[1]
    )


def _last_brady(conn, key: str, tz: str, now: datetime) -> StepVM:
    t = brady.tracker(conn, key, tz, now)
    since = t.since_last_text
    if not since:
        if t.standing_since_last:
            return StepVM("Last brady", "no date given", "notes mention occasional events")
        return StepVM("Last brady", NOT_STATED)
    if _SINCE_UNIT.fullmatch(since):
        since += " ago"
    when = f"{_abs_time(t.last_event_at, tz)}, " if t.last_event_at and t.time_stated else ""
    return StepVM("Last brady", since.removeprefix("last recorded "),
                  f"{when}from notes"
                  + (f"; {LATER_OCCASIONAL}" if t.standing_since_last else ""))


def _last_help(conn, key: str, tz: str, now: datetime) -> list[StepVM]:
    """The last event that needed help; no row when the notes name none."""
    day = brady.tracker(conn, key, tz, now).last_helped_day
    if day is None:
        return []
    n = (local_today(now, tz) - day).days
    text = {0: "today", 1: "yesterday"}.get(n, f"{n} days ago")
    return [StepVM("Last needing help", text, f"{day:%b} {day.day}, from notes")]


def _steps(conn, key: str, tz: str, now: datetime, items) -> list[StepVM]:
    """The "Path home" rows: newest statements only, never a judgement of readiness."""
    p = path_home(conn, key, tz, now)

    def note(at: str) -> str:
        return f"note {fmt_when(_parse(at), now, tz)}"

    def status(label: str, s) -> StepVM:
        if s is None or s.value in (None, "", "not_stated"):
            return StepVM(label, NOT_STATED)
        value = s.value.replace("_", " ")
        if s.day is not None and s.value == "stopped":
            value += f" {s.day:%b} {s.day.day}"
        return StepVM(label, value, note(s.at))

    oral = StepVM("By mouth", NOT_STATED)
    if p.oral is not None:
        parts = [f"{_num(p.oral.percent)}%"] if p.oral.percent is not None else []
        if p.oral.volume_ml is not None:
            parts.append(f"{_num(p.oral.volume_ml)} mL")
        span = {"24h": "24 h total, ", "shift": "one shift, "}.get(p.oral.period, "")
        if p.oral.period == "24h" and _SEVEN_TO_SEVEN.search(p.oral.quote):
            span = f"{_intake_when(p.oral.at, now, tz)}, "
        if p.oral.day is not None:
            span = f"24 h to 7 AM {p.oral.day + timedelta(days=1):%a}, "
        if p.oral.period == "not_stated" and parts:
            parts[0] = f"about {parts[0]}"
        oral = StepVM("By mouth", " \u00b7 ".join(parts), span + note(p.oral.at))
    today = local_today(now, tz)
    dated = sorted((i for i in items if i.due and _due_text(i.due, today)), key=lambda i: i.due.day)
    coming = ", ".join(dict.fromkeys(f"{i.label} {_due_text(i.due, today)}" for i in dated))
    b = latest_bottles(conn, key, now, tz)
    bottles = [] if b is None else [
        StepVM("Latest bottles", _bottle_total(b),
               (f"{_bottle_list(b)}, " if _itemized(b) else "") + note(b.at)
               + (f"; {_before_that(b.earlier)}" if b.earlier else ""))
    ]
    s = latest_shift(conn, key, tz, now)
    if s is not None:
        bottles.append(StepVM("Latest shift", f"{_shift_share(s)} by mouth", _shift_note(s, now, tz)))
    return [oral, *bottles, status("Bed", p.crib), status("Caffeine", p.caffeine),
            _last_brady(conn, key, tz, now), *_last_help(conn, key, tz, now),
            StepVM("Coming up", coming or "no dates in the notes")]


def _glucose(conn, key: str, tz: str, now: datetime) -> GlucoseVM | None:
    found = glucose.readings(conn, key, now)
    if not found:
        return None
    end = local_today(now, tz)
    start = end - timedelta(days=GLUCOSE_DAYS - 1)
    last = found[-1]

    def flag(r) -> str:
        return "flagged low" if r.low else "flagged high" if r.high else ""

    chart = []
    for r in found:
        here = r.at.astimezone(ZoneInfo(tz))
        if here.date() >= start:
            title = f"{_num(r.value)} mg/dL {flag(r)}".strip() + f", {_fmt_local(r.at, tz)}"
            chart.append((here.date(), here.hour + here.minute / 60, r.value,
                          "low" if r.low else "high" if r.high else "", title))
    low = sum(1 for c in chart if c[3] == "low")
    if chart:
        n = len(chart)
        count = f"{low} of {n} reading{'s' if n != 1 else ''} in the last {GLUCOSE_DAYS} days were flagged low"
    else:
        count = f"No readings in the last {GLUCOSE_DAYS} days"
    known = last.ref_low is not None and last.ref_high is not None
    return GlucoseVM(
        latest_text=f"{_num(last.value)} mg/dL", latest_flag=flag(last), when_text=fmt_ago(last.at, now, tz),
        count_text=count, chart=chart, start=start, end=end,
        range_text=f"{_num(last.ref_low)} to {_num(last.ref_high)} mg/dL" if known else "",
        changes=[(c.day, c.text) for c in glucose.feed_changes(conn, key, tz, now) if c.day >= start],
        ref=(last.ref_low, last.ref_high) if known else (None, None),
        table=[(_fmt_local(r.at, tz), f"{_num(r.value)} mg/dL", flag(r)) for r in reversed(found)],
    )


def _ordinal(v: float) -> str:
    if v > 99:
        return "above 99th"
    if v < 1:
        return "below 1st"
    n = round(v)
    return f"{n}{'th' if n % 100 in (11, 12, 13) else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def _percentiles(p: PatientConfig, series: dict[str, list], noted: list, tz: str) -> PercentileVM | None:
    """The care team's percentiles beside the calculated ones, for the same measurement day."""
    last = noted[-1] if noted else None
    day = (last.measured or local_day(last.at, tz)) if last else None
    rows, calculated = [], False
    for name, kind in _GROWTH_KINDS.items():
        pts = [x for x in series[name] if day is None or x[0] <= day]
        calc = growthstd.percentile(p, kind, pts[-1][1], pts[-1][0]) if pts else None
        calculated = calculated or calc is not None
        theirs = getattr(last, name) if last else None
        rows.append((name.capitalize(), _ordinal(theirs) if theirs is not None else "-",
                     _ordinal(calc) if calc is not None else "-"))
    if not last and not calculated:
        return None
    weekly = [_ordinal(x.weight) for x in noted if x.weight is not None and last and x.chart[:6] == last.chart[:6]]
    return PercentileVM(
        chart=last.chart if last else "", when=f"{day:%b} {day.day}" if day else "", calculated=calculated,
        rows=rows, weekly=weekly if len(weekly) > 1 else [])


def _growth_bands(p: PatientConfig, series: dict[str, list]) -> dict[str, list[growthstd.Band]]:
    return {
        name: growthstd.bands(p, _GROWTH_KINDS[name], pts[0][0], pts[-1][0]) if pts else []
        for name, pts in series.items()
    }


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
    order, feed, intake, idfs = _feeding_parts(conn, key, now, tz)
    card = _card(conn, p, tz, now)  # one definition of has_data and brady marks
    brady_text, strip = _brady(conn, key, tz, now)
    items = followups.visible(followups.compute(conn, key, tz, now), now)
    intake_series = _intake_series(conn, key, tz, now)
    sugar = _glucose(conn, key, tz, now)  # has its own section, so it leaves the lab list
    notes = _notes(conn, key, tz, now)
    points = {
        name: daily_points(conn, key, kind, tz, today)
        for name, kind in _GROWTH_KINDS.items()
    }
    series = {name: [(local_day(x.at, tz), x.value) for x in pts] for name, pts in points.items()}
    gain = gain_g_per_kg_day(points["weight"])
    bands = _growth_bands(p, series)
    fvms = sorted((_followup_vm(i, tz, now) for i in items), key=lambda f: (f.reviewed, f.later))  # open first
    return DetailVM(
        header=HeaderVM(key, p.label, age_text, stay_text, *_day_corrected(p, today)),
        has_data=card.has_data,
        followups=fvms,
        unreviewed_followups=sum(1 for f in fvms if not f.reviewed and not f.later),
        growth=GrowthVM(
            **series,
            latest_text=weight_text,
            change_text=change_text,
            length_head_text=length_head_text,
            tags={"weight": _tag(g.latest), "length_head": length_head_tag},
            latest_lboz=fmt_lb_oz(g.latest.value if g.latest else None),
            latest_lboz_words=fmt_lb_oz_words(g.latest.value if g.latest else None),
            gain_text=f"Average gain over the last week: {gain:.0f} g/kg/day" if gain is not None else "",
            bands=bands,
            percentiles=_percentiles(p, series, growthnote.noted_history(conn, key, now), tz),
            babies={"male": "boys", "female": "girls"}.get(p.sex, "") if any(bands.values()) else "",
        ),
        feeding=FeedingVM(
            order_text=order or NOT_STATED,
            latest_feed_text=feed or NOT_STATED,
            idfs_text=idfs or NOT_STATED,
            intake_text=intake or NOT_STATED,
            intake_series=intake_series,
            tag=TAG_NOTE if (order or feed or intake or idfs) else "",
            intake_marks=[
                (d.strftime("%a"), round(ml), "count", f"{d:%A}: {_num(round(ml))} mL")
                for d, ml in intake_series[-7:]
            ],
            intake_caption=(
                "Each day runs 7 AM to 7 AM. Last 7 with a stated total, oldest first: "
                + ", ".join(_num(round(ml)) for _, ml in intake_series[-7:])
                + " mL"
                if intake_series
                else ""
            ),
            idfs_present=bool(idfs),
            idfs_history=_idfs_history(conn, key, tz, now) if idfs else [],
        ),
        brady=BradyVM(
            text=brady_text,
            strip=strip,
            total_text=_brady_week(brady.tracker(conn, key, tz, now)),
            marks=card.brady_marks,
            has_data=card.brady_has_data,
        ),
        labs=[x for x in _labs(conn, key, tz, now) if sugar is None or "glucose" not in x.name.lower()],
        notes=notes,
        summary=build_summary(
            conn, cfg, key, now, {n.doc_id for n in notes}, card.has_data
        ),
        card=card,
        steps=_steps(conn, key, tz, now, items) if card.has_data else [],
        glucose=sugar,
    )


SUMMARY_STALE_AFTER = timedelta(hours=36)
SUMMARY_FOLDED = frozenset({"Goals", "Questions to ask the care team"})
SUMMARY_SECTIONS = (
    ("progress", "Progress"),
    ("concerns", "Concerns"),
    ("goals", "Goals"),
    ("questions_for_team", "Questions to ask the care team"),
)
_ISO_DATE = re.compile(r"(?<![\d-])(\d{4})-(\d{2})-(\d{2})(?![\d-])")
_ANCHOR_BY_PREFIX = {
    "wt": ("#growth", "weights"),
    "len": ("#growth", "lengths"),
    "head": ("#growth", "head size"),
    "order": ("#feeds", "feeding orders"),
    "intake": ("#feeds", "intake"),
    "idfs": ("#feeds", "feeding skills score"),
    "brady": ("#brady", "bradycardia counts"),
    "lab": ("#tests", "labs"),
    "oral": ("#pathhome", "amount by mouth"),
    "bed": ("#pathhome", "bed"),
    "caffeine": ("#pathhome", "caffeine"),
}


def friendly_dates(text: str) -> str:
    """Full ISO dates as "Dec 14"; anything that is not a real date is left alone."""

    def one(m: re.Match) -> str:
        try:
            return f"{date(int(m[1]), int(m[2]), int(m[3])):%b} {int(m[3])}"
        except ValueError:
            return m[0]

    return _ISO_DATE.sub(one, text)


def local_date_for(cfg: Config, now: datetime) -> str:
    return aware_utc(now, NAIVE_NOW).astimezone(ZoneInfo(cfg.timezone)).date().isoformat()


def _note_labels(conn, key: str, tz: str, ids: set[str]) -> dict[str, tuple[str, str]]:
    """doc_id -> ("progress note, Dec 14", "progress note, Dec 14, 4:30 PM") for listed notes."""
    out = {}
    for r in conn.execute(
        "SELECT doc_id, type_label, written_at FROM notes WHERE patient_key=?", (key,)
    ):
        if r["doc_id"] not in ids:
            continue
        kind = (r["type_label"] or "note").lower()
        kind = kind[:-1] if kind.endswith("notes") else kind
        written = _parse(r["written_at"])
        if written is None:
            out[r["doc_id"]] = (kind, kind)
            continue
        local = written.astimezone(ZoneInfo(tz))
        day = f"{kind}, {local:%b} {local.day}"
        out[r["doc_id"]] = (day, f"{day}, {local:%-I:%M %p}")
    return out


def _ref_docs(conn, key: str, tz: str) -> tuple[dict[str, str], dict[str, str]]:
    """({event ref: doc_id}, {resp ref: doc_id}): the note a derived item came from."""
    events, resps = {}, {}
    for r in conn.execute(
        "SELECT doc_id, category, quote FROM note_events WHERE patient_key=? "
        "AND category IS NOT NULL AND quote IS NOT NULL ORDER BY at, rowid",
        (key,),
    ):
        events.setdefault(f"event:{r['category']}:{followups.quote_key(r['quote'])}", r["doc_id"])
    for r in conn.execute(
        "SELECT doc_id, at FROM resp_support WHERE patient_key=? AND at IS NOT NULL "
        "AND doc_id IS NOT NULL ORDER BY at, rowid",
        (key,),
    ):
        resps[f"resp:{local_day(r['at'], tz)}"] = r["doc_id"]  # the day's latest note wins
    return events, resps


def _source_links(
    refs: list[str],
    notes: dict[str, tuple[str, str]],
    docs: tuple[dict[str, str], dict[str, str]],
    has_data: bool,
) -> list[SourceLinkVM]:
    out: list[tuple[SourceLinkVM, str]] = []  # (link, label with time)

    def add(label: str, href: str, long: str | None = None) -> None:
        link = SourceLinkVM(label, href)
        if all(x[0] != link for x in out):
            out.append((link, long or label))

    def note_or(doc: str | None, fallback_label: str) -> None:
        if doc in notes:
            add(notes[doc][0], f"#note-{doc}", notes[doc][1])
        else:
            add(fallback_label, "#notes")

    for ref in refs:
        prefix, _, rest = ref.partition(":")
        if prefix == "note":
            note_or(rest, "care team notes")
        elif prefix in _ANCHOR_BY_PREFIX:
            href, label = _ANCHOR_BY_PREFIX[prefix]
            add(label, href if has_data or href == "#growth" else "#nodata")
        elif prefix == "event":
            note_or(docs[0].get(ref), "care team notes")
        elif prefix == "resp":
            note_or(docs[1].get(ref), "breathing support in the notes")
    names = [link.label for link, _ in out]
    # Two links that would read the same get the time added.
    return [
        SourceLinkVM(long, link.href) if names.count(link.label) > 1 else link
        for link, long in out
    ]


def _changed_title(conn, key: str, local_date: str) -> str:
    last = summary_store.previous(conn, key, local_date)
    if last is None:
        return "What changed in the last day"
    day, written = date.fromisoformat(last[0]), date.fromisoformat(local_date)
    if (written - day).days == 1:
        return "What changed since yesterday's summary"
    return f"What changed since the summary of {day:%b} {day.day}"


def build_summary(
    conn: sqlite3.Connection,
    cfg: Config,
    key: str,
    now: datetime,
    note_ids: set[str],
    has_data: bool,
) -> SummaryVM:
    now = aware_utc(now, NAIVE_NOW)
    tz = cfg.timezone
    try:
        got = summary_store.latest(conn, key)
        today = summary_store.today_row(conn, key, local_date_for(cfg, now))
    except sqlite3.OperationalError:
        got = today = None  # database from before the summaries table
    failed = today is not None and today.status != "ok"
    created = _parse(got.created_at) if got is not None else None
    if got is None or got.facts is None or created is None:
        return SummaryVM("", "", [], False, True, failed)
    through = _parse(got.through_note_at)
    notes = _note_labels(conn, key, tz, note_ids)
    docs = _ref_docs(conn, key, tz)
    sections = []
    since = _parse(got.row.since_at)  # None: written before summary-v3, nothing to compare with
    leading = (("whats_new", _changed_title(conn, key, got.local_date)),) if since else ()
    for attr, title in (*leading, *SUMMARY_SECTIONS):
        items = [
            SummaryItemVM(
                friendly_dates(i.text), _source_links(i.refs, notes, docs, has_data)
            )
            for i in getattr(got.facts, attr)
        ]
        if items or attr == "whats_new":  # nothing new is said, not left out
            sections.append((title, items))
    return SummaryVM(
        through_text=_fmt_local(through, tz) if through else NOT_STATED,
        generated_text=fmt_when(created, now, tz),
        sections=sections,
        stale=now - created > SUMMARY_STALE_AFTER,
        none_yet=False,
        last_attempt_failed=failed,
        folded=SUMMARY_FOLDED,
    )


# --- "Getting there" strip (Plan 4) -------------------------------------------------------
CONTEXT_UNAVAILABLE = "Drive time and weather are not available right now."
DRIVE_UNAVAILABLE = "Drive time is not available right now."
WEATHER_UNAVAILABLE = "Weather is not available right now."


@dataclass(frozen=True)
class HourVM:
    time_text: str  # "8 AM"
    temp_text: str  # "41°F"
    short_text: str  # "Cloudy"
    precip_text: str  # "20% precipitation", or ""


@dataclass(frozen=True)
class ContextVM:
    drive_out_text: str = ""  # "22 min now, 18 min with no traffic", "" when unknown
    drive_back_text: str = ""
    weather_now_text: str = ""
    hours: list[HourVM] = field(default_factory=list)
    as_of_text: str = ""  # "as of 7:15 AM" when any shown value is not from the latest fetch
    stale: bool = False
    available: bool = False  # False: show the one calm line
    loading: bool = False  # another request is fetching right now and nothing is cached yet


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _as_of(payload: dict, row_at: datetime) -> datetime:
    try:
        return _utc(datetime.fromisoformat(str(payload["as_of"])))
    except (KeyError, ValueError):
        return _utc(row_at)


def _drive_text(row) -> str:
    if row is None:
        return ""
    p = row.payload
    try:
        return f"{int(p['minutes_now'])} min now, {int(p['minutes_free'])} min with no traffic"
    except (KeyError, TypeError, ValueError):
        return ""


def _hour_vm(h: dict, tz: str) -> HourVM:
    when = datetime.fromisoformat(str(h["start_local"])).astimezone(ZoneInfo(tz))
    pct = h.get("precip_pct")
    return HourVM(
        time_text=f"{when:%-I %p}",
        temp_text=f"{int(h['temp_f'])}°F",
        short_text=str(h["short"]),
        precip_text="" if pct is None else f"{int(pct)}% precipitation",
    )


def build_context(conn: sqlite3.Connection, cfg, now: datetime) -> ContextVM:
    """The strip from the cache only: never fetches, never carries an address or coordinate."""
    from nicu.context import cache

    tz = cfg.timezone
    try:
        out, back, wx = (cache.get(conn, k) for k in ("drive_out", "drive_back", "weather"))
    except sqlite3.Error:
        return ContextVM()
    drive_out, drive_back = _drive_text(out), _drive_text(back)
    weather_now, hours = "", []
    if wx is not None and wx.payload.get("now"):
        try:
            first = _hour_vm(wx.payload["now"], tz)
            hours = [_hour_vm(h, tz) for h in wx.payload.get("next", [])]
            weather_now = f"Now {first.temp_text}, {first.short_text}"
            if first.precip_text:
                weather_now += f", {first.precip_text}"
        except (KeyError, TypeError, ValueError):
            weather_now, hours = "", []
    shown = [
        (row, text)
        for row, text in ((out, drive_out), (back, drive_back), (wx, weather_now))
        if text
    ]
    if not shown:
        pending = any(r is not None and r.status == "pending" for r in (out, back, wx))
        return ContextVM(loading=pending)
    stale_at = [_as_of(row.payload, row.fetched_at) for row, _ in shown if row.status != "ok"]
    as_of_text = ""
    if stale_at:
        when = min(stale_at).astimezone(ZoneInfo(tz))
        same_day = when.date() == _utc(now).astimezone(ZoneInfo(tz)).date()
        as_of_text = f"as of {when:%-I:%M %p}" if same_day else f"as of {when:%a %-I:%M %p}"
    return ContextVM(
        drive_out_text=drive_out,
        drive_back_text=drive_back,
        weather_now_text=weather_now,
        hours=hours,
        as_of_text=as_of_text,
        stale=bool(stale_at),
        available=True,
    )
