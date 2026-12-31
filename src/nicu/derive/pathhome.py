"""What the notes last said about the usual steps toward going home.

Each value is the newest note statement at or before `now`, never a judgement: the page
says when it was written and that the care team decides. Percent trend: the last stated
percent by mouth per local day over the last 7 days, whole-day totals only.

Bed and caffeine come from doctors' and nurses' notes when any state them: therapists' notes
carry copied background that can be days old. A percent by mouth is preferred to a newer
total in mL alone, as long as it is recent (PERCENT_KEEP).

The share of a day comes from the best source there is: the doctors' intake table (mL by mouth
of mL given), then a stated 24 h percentage, then a line without a period ("~50% PO"), which is
rounded, repeated for days and therefore only "about".
"""

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from nicu.derive.brady import parse_event_date
from nicu.derive.intaketable import tables
from nicu.derive.timeutil import local_day, today
from nicu.derive.visits import NAIVE_NOTE_TIME, NAIVE_NOW, aware_utc

TREND_DAYS = 7
DAY_START = timedelta(hours=7)  # 24 h totals run 7 AM to 7 AM
PERCENT_KEEP = timedelta(hours=36)
_ROLLING = re.compile(r"\b(?:past|last|previous)\s+24\s*(?:h|hrs?|hours?)\b", re.IGNORECASE)
_SEVEN_TO_SEVEN = re.compile(r"\b0?7(?::?00)?\s*(?:am?)?\s*(?:-|to)\s*0?7(?::?00)?\s*(?:am?)?\b", re.IGNORECASE)
CHARTING_ROLES = frozenset({"physician_neonatology", "physician_other", "nurse"})


@dataclass(frozen=True)
class Status:
    value: str
    at: str
    doc_id: str
    day: date | None = None  # the date the note gives for it ("stopped 11/11")


@dataclass(frozen=True)
class Oral:
    volume_ml: float | None
    percent: float | None
    period: str
    at: str
    doc_id: str
    quote: str = field(default="", repr=False)
    day: date | None = None  # the 7 AM to 7 AM day of an intake table


@dataclass(frozen=True)
class PathHome:
    oral: Oral | None = None
    crib: Status | None = None
    caffeine: Status | None = None
    oral_percents: list[float] = field(default_factory=list)  # oldest first
    share_days: list[tuple[date, float | None]] = field(default_factory=list)  # see share_week
    share_about: frozenset[date] = frozenset()  # days that only have a rounded line
    share_week_ago: float | None = None  # the share exactly 7 days before the newest one


def _instant(ts: str) -> datetime:
    return aware_utc(datetime.fromisoformat(ts), NAIVE_NOTE_TIME)


def _rows(conn, sql: str, key: str, now: datetime) -> list[sqlite3.Row]:
    """Rows at or before `now`, oldest first."""
    rows = [r for r in conn.execute(sql, (key,)) if _instant(r["at"]) <= now]
    return sorted(rows, key=lambda r: (_instant(r["at"]), r["doc_id"]))


def covered_day(at: str, tz: str, quote: str = "") -> date:
    """The 7 AM to 7 AM day a 24 h total covers: the last one that ended before the note.

    "In the past 24 hours" runs up to the note itself, so it counts for the day it overlaps most:
    written at 1 AM on Tuesday, it is Monday's.
    """
    local = _instant(at).astimezone(ZoneInfo(tz)).replace(tzinfo=None) - DAY_START
    if _ROLLING.search(quote) and not _SEVEN_TO_SEVEN.search(quote):
        return (local - timedelta(hours=12)).date()
    return local.date() - timedelta(days=1)


def share_week(shares: dict[date, float], now_day: date) -> list[tuple[date, float | None]]:
    """The share by mouth of each day of the past week, from the first day with any by mouth.

    A day the notes give no share for is None, never 0. The week ends at the newest day a note
    can be expected for: yesterday's total is written during today.
    """
    fed = [d for d, p in shares.items() if p > 0]
    if not fed:
        return []
    end = max(max(shares), now_day - timedelta(days=2))
    start = max(min(fed), end - timedelta(days=TREND_DAYS - 1))
    days = [start + timedelta(days=n) for n in range((end - start).days + 1)]
    found = [(d, shares.get(d)) for d in days]
    return found if any(p is not None for _, p in found) else []


def _best_day(stated: list[sqlite3.Row], table: dict, tz: str) -> Oral | None:
    """The newest day with an exact share: from the table, else as a note states it."""
    said = [r for r in stated if r["percent"] is not None]
    r = said[-1] if said else None
    day = max(table, default=None)
    if day is not None and (r is None or covered_day(r["at"], tz, r["quote"] or "") <= day):
        t = table[day]
        return Oral(t.by_mouth_ml, t.percent, "24h", t.at, t.doc_id, day=day)
    return None if r is None else Oral(r["volume_ml"], r["percent"], "24h", r["at"], r["doc_id"], r["quote"] or "")


def path_home(conn: sqlite3.Connection, key: str, tz: str, now: datetime) -> PathHome:
    now = aware_utc(now, NAIVE_NOW)
    roles = dict(conn.execute("SELECT doc_id, role FROM visits WHERE patient_key=?", (key,)).fetchall())
    newest: dict[str, Status] = {}
    stated = _rows(conn, "SELECT * FROM care_status WHERE patient_key=? AND at IS NOT NULL", key, now)
    for r in sorted(stated, key=lambda r: roles.get(r["doc_id"]) in CHARTING_ROLES):  # stable: these win
        newest[r["kind"]] = Status(r["value"], r["at"], r["doc_id"],
                                   parse_event_date(r["date_text"], local_day(r["at"], tz)))
    totals = _rows(conn, "SELECT * FROM oral_totals WHERE patient_key=? AND at IS NOT NULL", key, now)
    whole = [r for r in totals if r["period"] != "shift"]
    start = today(now, tz) - timedelta(days=TREND_DAYS - 1)
    by_day = {local_day(r["at"], tz): r["percent"] for r in whole if r["percent"] is not None}
    table = tables(conn, key, tz, now).days

    def by_covered_day(rows) -> dict[date, float]:
        return {covered_day(r["at"], tz, r["quote"] or ""): r["percent"] for r in rows if r["percent"] is not None}
    stated_24h = [r for r in whole if r["period"] == "24h"]
    exact = by_covered_day(stated_24h) | {d: t.percent for d, t in table.items()}
    shares = by_covered_day(whole) | exact
    newest_share = max(shares, default=None)
    last = (whole or totals or [None])[-1]
    percents = [r for r in whole if r["percent"] is not None]
    if percents and _instant(last["at"]) - _instant(percents[-1]["at"]) <= PERCENT_KEEP:
        last = percents[-1]
    oral = None if last is None else Oral(
        last["volume_ml"], last["percent"], last["period"], last["at"], last["doc_id"], last["quote"] or "")
    best = _best_day(stated_24h, table, tz)
    if best is not None and (oral is None or _instant(oral.at) - _instant(best.at) <= PERCENT_KEEP):
        oral = best
    return PathHome(
        oral=oral,
        crib=newest.get("crib"), caffeine=newest.get("caffeine"),
        oral_percents=[p for d, p in sorted(by_day.items()) if d >= start],
        share_days=share_week(shares, today(now, tz)),
        share_about=frozenset(shares.keys() - exact.keys()),
        share_week_ago=shares.get(newest_share - timedelta(days=7)) if newest_share else None,
    )
