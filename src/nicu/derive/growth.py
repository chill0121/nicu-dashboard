"""Weight, length and head measurements per local day."""

import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime

from nicu.derive.timeutil import local_day

TREND_DAYS = 7


@dataclass(frozen=True)
class Point:
    value: float
    at: str
    source: str


@dataclass(frozen=True)
class Growth:
    latest: Point | None
    change_g: float | None
    trend_7d: list[Point] = field(default_factory=list)
    length: Point | None = None
    head: Point | None = None
    previous: Point | None = None  # the weight change_g counts from


def daily_points(conn: sqlite3.Connection, key: str, kind: str, tz: str, today: date) -> list[Point]:
    """One point per local day (<= today), ordered by day.

    Within a day an API value beats a note value; among equals the latest `at` wins.
    A note value equal to the last charted (API) one from an earlier day is skipped: notes
    repeat the last weight until the next one is charted, so it is not a new measurement.
    """
    rows = conn.execute(
        "SELECT value, at, source FROM measurements "
        "WHERE patient_key=? AND kind=? AND value IS NOT NULL ORDER BY at",
        (key, kind),
    )
    best: dict[date, Point] = {}
    charted: Point | None = None  # the newest API point so far
    for r in rows:
        day = local_day(r["at"], tz)
        if day > today:
            continue
        p = Point(float(r["value"]), r["at"], r["source"])
        if p.source == "api":
            charted = p
        elif charted and p.value == charted.value and local_day(charted.at, tz) < day:
            continue
        cur = best.get(day)
        if cur is None or (p.source == "api") >= (cur.source == "api"):
            best[day] = p  # rows are time-ordered, so >= keeps the latest among equals
    return [best[d] for d in sorted(best)]


def growth(conn: sqlite3.Connection, key: str, tz: str, today: date) -> Growth:
    weights = daily_points(conn, key, "weight_g", tz, today)
    change = weights[-1].value - weights[-2].value if len(weights) >= 2 else None
    length = daily_points(conn, key, "length_cm", tz, today)
    head = daily_points(conn, key, "head_cm", tz, today)
    return Growth(
        latest=weights[-1] if weights else None,
        change_g=change,
        trend_7d=weights[-TREND_DAYS:],
        length=length[-1] if length else None,
        head=head[-1] if head else None,
        previous=weights[-2] if len(weights) >= 2 else None,
    )


def gain_g_per_kg_day(weights: list[Point]) -> float | None:
    """Average daily gain per kg over the last week: between the newest weight and the oldest one
    up to 7 days before it, over their mean. None when those are less than 5 days apart."""
    if not weights:
        return None
    last = weights[-1]
    end = datetime.fromisoformat(last.at)
    for p in weights:
        days = round((end - datetime.fromisoformat(p.at)).total_seconds() / 86400)
        if days <= 7:
            return (last.value - p.value) / ((last.value + p.value) / 2000) / days if days >= 5 else None
    return None
