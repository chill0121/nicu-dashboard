"""Feeding from note facts. None on any field means "not stated".

latest_feeding: the feed fields come from the latest observed feed (`feeds`). The IDFS
scores come from the latest `idfs_scores` entry by note time, which is often a different
note (nursing notes state IDFS apart from the feed). Feeding orders are not feeds.

feeding_card: the "Current order" (latest feeding_orders row, always labelled
"ordered"), the latest observed feed (route not_stated unless the note named it), the
latest IDFS scores and the latest intake row (its `at` is the note time; the period the
intake covers is left unlabelled). Every part considers rows with a note time at or
before `now` only (naive stored times are read as UTC, unparseable ones are skipped);
ties go to the greatest doc_id, then to the row stored last (highest rowid: a note
with several IDFS or intake rows gives its last one). An order written more than
ORDER_MAX_AGE before `now` is not current (order None).
"""

import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from nicu.derive.visits import NAIVE_NOW, aware_utc

# "Nippled 15 ml", "drank 25 mL from a Dr. Brown bottle", "took 25 mL PO"
_BOTTLE_WORDS = re.compile(r"\bnippl|\bbottle|\bp\.?o\b|\bby mouth\b|\bdr\.? brown", re.IGNORECASE)
# Words that bring a second, different amount into the same sentence.
_OTHER_AMOUNT = re.compile(r"\bof\b|gavage|tube|\bng\b|\bog\b|remain|total|goal|order", re.IGNORECASE)
_ML = re.compile(r"(\d+(?:\.\d+)?)\s*ml\b", re.IGNORECASE)
BOTTLES_MAX_AGE = timedelta(hours=24)

ORDER_MAX_AGE = timedelta(days=7)  # an older order is not shown as "current"


def _instant(ts: str) -> datetime | None:
    """Stored time as an aware instant (naive = UTC, as in timeutil); None if unparseable."""
    try:
        dt = datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


@dataclass(frozen=True)
class Feeding:
    volume_ml: float | None
    duration_min: float | None
    route: str | None
    milk: str | None
    at: str
    doc_id: str
    idfs_readiness: int | None = None
    idfs_quality: int | None = None
    idfs_at: str | None = None
    source: str = "note"


@dataclass(frozen=True)
class FeedingOrderView:
    cal_per_oz: float | None
    milk: str | None
    fortifier: str | None
    route: str | None
    volume_ml: float | None
    duration_min: float | None
    ml_per_kg_day: float | None
    interval_hours: float | None
    at: str
    doc_id: str
    kind: str = "ordered"
    source: str = "note"


@dataclass(frozen=True)
class IdfsView:
    readiness: int | None
    quality: int | None
    at: str
    doc_id: str
    source: str = "note"


@dataclass(frozen=True)
class IntakeView:
    total_ml: float | None
    ml_per_kg: float | None
    at: str
    doc_id: str
    source: str = "note"


@dataclass(frozen=True)
class Bottles:
    """The bottle amounts one note states: the part of each feed taken by mouth."""

    volumes: list[float]
    at: str
    doc_id: str

    @property
    def total_ml(self) -> float:
        return sum(self.volumes)


@dataclass(frozen=True)
class FeedingCard:
    order: FeedingOrderView | None
    latest_feed: Feeding | None
    idfs: IdfsView | None
    intake: IntakeView | None


def _latest(conn: sqlite3.Connection, sql_cols: str, table: str, key: str,
            now: datetime | None) -> dict | None:
    rows = conn.execute(
        f"SELECT {sql_cols}, at, doc_id, rowid AS _rowid FROM {table} "
        "WHERE patient_key=? AND at IS NOT NULL ORDER BY at DESC, doc_id DESC, rowid DESC",
        (key,),
    )
    if now is None:
        r = rows.fetchone()
        return _strip(r) if r else None
    best = None
    for r in rows:
        at = _instant(r["at"])
        rank = (at, r["doc_id"], r["_rowid"])
        if at is not None and at <= now and (best is None or rank > best[0]):
            best = (rank, r)
    return _strip(best[1]) if best else None


def _strip(r: sqlite3.Row) -> dict:
    d = dict(r)
    d.pop("_rowid")
    return d


def latest_feeding(conn: sqlite3.Connection, key: str, now: datetime | None = None) -> Feeding | None:
    """Latest feed by `at`; ties go to the greatest doc_id (deterministic).

    With `now`, only feeds and IDFS entries written at or before it count.
    """
    r = _latest(conn, "volume_ml, duration_min, route, milk", "feeds", key, now)
    if r is None:
        return None
    i = _latest(conn, "readiness, quality", "idfs_scores", key, now)
    idfs = ({"idfs_readiness": i["readiness"], "idfs_quality": i["quality"], "idfs_at": i["at"]}
            if i else {})  # fmt: skip
    return Feeding(**r, **idfs)


def is_bottle(route: str | None, quote: str | None) -> bool:
    return route == "bottle" or (route != "tube" and bool(_BOTTLE_WORDS.search(quote or "")))


def latest_bottles(conn: sqlite3.Connection, key: str, now: datetime) -> Bottles | None:
    """The bottles of the newest note that states any, if written in the last 24 hours. Amounts of
    different notes are never added: a therapist and a nurse often describe the same bottle.

    A list such as "22 ml, 7 ml, 7 ml, and 22 ml" is read from the words, because equal amounts
    may be stored once; a sentence that also names another amount keeps the stored ones."""
    by_note: dict[tuple[datetime, str, str], dict[str, list[float]]] = {}
    for r in conn.execute(
        "SELECT at, doc_id, volume_ml, route, quote FROM feeds WHERE patient_key=? AND at IS NOT NULL"
        " AND volume_ml IS NOT NULL ORDER BY rowid", (key,)
    ):
        at = _instant(r["at"])
        if at is None or not now - BOTTLES_MAX_AGE <= at <= now or not is_bottle(r["route"], r["quote"]):
            continue
        by_note.setdefault((at, r["doc_id"], r["at"]), {}).setdefault(r["quote"] or "", []).append(r["volume_ml"])
    if not by_note:
        return None
    _, doc_id, at = newest = max(by_note)
    volumes: list[float] = []
    for quote, stored in by_note[newest].items():
        said = [float(x) for x in _ML.findall(quote)]
        volumes += said if set(stored) <= set(said) and not _OTHER_AMOUNT.search(quote) else stored
    return Bottles(volumes, at, doc_id)


def feeding_card(conn: sqlite3.Connection, key: str, tz: str, now: datetime) -> FeedingCard:
    """The feeding card parts (module docstring). `tz` is kept for the card interface."""
    now = aware_utc(now, NAIVE_NOW)
    o = _latest(conn, "cal_per_oz, milk, fortifier, route, volume_ml, duration_min,"
                " ml_per_kg_day, interval_hours", "feeding_orders", key, now)  # fmt: skip
    if o is not None and now - _instant(o["at"]) > ORDER_MAX_AGE:
        o = None
    i = _latest(conn, "readiness, quality", "idfs_scores", key, now)
    n = _latest(conn, "total_ml, ml_per_kg", "intakes", key, now)
    return FeedingCard(
        order=FeedingOrderView(**o) if o else None,
        latest_feed=latest_feeding(conn, key, now),
        idfs=IdfsView(**i) if i else None,
        intake=IntakeView(**n) if n else None,
    )
