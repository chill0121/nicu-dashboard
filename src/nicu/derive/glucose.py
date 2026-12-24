"""Blood sugar readings, and the feeding changes worth seeing beside them."""

import itertools
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime

from nicu.derive.feeding import _instant
from nicu.derive.feedplan import dated_lengths, order_minutes
from nicu.derive.pathhome import CHARTING_ROLES
from nicu.derive.timeutil import local_day

# Therapists and lactation notes carry older feeding text forward, so they never date a change.
_FEED_ROLES = CHARTING_ROLES | {"dietitian", "unknown"}
_NOT_BLOOD = re.compile(r"urine|csf|spinal|fluid|\bua\b|dipstick|tolerance", re.IGNORECASE)


@dataclass(frozen=True)
class Reading:
    at: datetime
    value: float
    low: bool
    high: bool
    ref_low: float | None
    ref_high: float | None


@dataclass(frozen=True)
class FeedChange:
    day: date
    text: str


def readings(conn: sqlite3.Connection, key: str, now: datetime) -> list[Reading]:
    """Every blood glucose result in mg/dL up to `now`, oldest first. The lab's flag decides low
    and high; only a result without one is compared with its own range."""
    out = []
    for r in conn.execute(
        "SELECT * FROM labs WHERE patient_key=? AND value IS NOT NULL AND name LIKE '%glucose%'", (key,)
    ):
        at = _instant(r["at"])
        if at is None or at > now or _NOT_BLOOD.search(r["name"]) or (r["unit"] or "").lower() != "mg/dl":
            continue
        flag, v, lo, hi = r["flag"] or "", float(r["value"]), r["ref_low"], r["ref_high"]
        low = flag.startswith("L") or (not flag and lo is not None and v < lo)
        high = flag.startswith("H") or (not flag and hi is not None and v > hi)
        out.append(Reading(at, v, low, high, lo, hi))
    return sorted(out, key=lambda x: x.at)


def _changes(by_day: dict[date, float], sure: frozenset[date] = frozenset()) -> list[tuple[date, float, float]]:
    """(day, old, new). A single stated day that goes straight back is a copied old value, not
    two changes, unless the notes date it (`sure`)."""
    days = sorted(by_day)
    vals = [by_day[d] for d in days]
    keep = [
        i for i in range(len(days))
        if days[i] in sure or not (0 < i < len(days) - 1 and vals[i - 1] == vals[i + 1] != vals[i])
    ]
    return [
        (days[b], vals[a], vals[b]) for a, b in itertools.pairwise(keep) if vals[a] != vals[b]
    ]


def feed_changes(conn: sqlite3.Connection, key: str, tz: str, now: datetime) -> list[FeedChange]:
    """Days on which the stated calories or tube feed length changed, oldest first. The last
    value stated on a day counts for that day; a length a doctor's plan gives with its date counts
    for that date, and replaces an order that was not updated yet."""
    calories: dict[date, float] = {}
    minutes: dict[date, float] = {}
    roles = dict(conn.execute("SELECT doc_id, role FROM visits WHERE patient_key=?", (key,)).fetchall())
    for r in conn.execute(
        "SELECT at, doc_id, cal_per_oz AS cal, duration_min AS mins, 1 AS ordered FROM feeding_orders WHERE patient_key=:k "
        "AND at IS NOT NULL AND COALESCE(route,'') NOT IN ('bottle','breast') "
        "UNION ALL SELECT at, doc_id, NULL, duration_min, 0 FROM feeds WHERE patient_key=:k "
        "AND at IS NOT NULL AND route='tube' ORDER BY 1, 2", {"k": key},
    ):
        at = _instant(r["at"])
        if at is None or at > now or (roles.get(r["doc_id"]) or "unknown") not in _FEED_ROLES:
            continue
        day = local_day(r["at"], tz)
        if r["cal"] is not None:
            calories[day] = float(r["cal"])
        if r["mins"] is not None:
            plan = order_minutes(conn, key, tz, now, r["doc_id"], float(r["mins"])) if r["ordered"] else None
            minutes[day] = plan.minutes if plan else float(r["mins"])
    plans = {p.day: p.minutes for p in dated_lengths(conn, key, tz, now)}
    minutes.update(plans)
    found: dict[date, list[str]] = {}
    for day, a, b in _changes(calories):
        found.setdefault(day, []).append(f"calories {'raised' if b > a else 'lowered'} from {a:g} to {b:g} cal/oz")
    for day, a, b in _changes(minutes, frozenset(plans)):
        word = "lengthened" if b > a else "shortened"
        found.setdefault(day, []).append(f"tube feeds {word} from {a:g} to {b:g} minutes")
    texts = {d: "; ".join(t) for d, t in found.items()}
    return [FeedChange(d, texts[d][0].upper() + texts[d][1:]) for d in sorted(texts)]
