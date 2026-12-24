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
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from nicu.derive.visits import NAIVE_NOW, aware_utc

# "Nippled 15 ml", "drank 25 mL from a Dr. Brown bottle", "took 25 mL PO"
_BOTTLE_WORDS = re.compile(r"\bnippl|\bbottle|\bp\.?o\b|\bby mouth\b|\bdr\.? brown|\bultra preemie\b", re.IGNORECASE)
# Words that bring a second, different amount into the same sentence.
_OTHER_AMOUNT = re.compile(r"\bof\b|gavage|tube|\bng\b|\bog\b|remain|total|goal|order", re.IGNORECASE)
# "22 ml" and also "21, 42, & 15 mls": numbers in a list share the unit at its end.
_NUM = re.compile(r"\d+(?:\.\d+)?")
_ML = re.compile(r"(?<![\d/.a-z])\d+(?:\.\d+)?(?:\s*(?:,\s*(?:&|and\b)?|&|and\b)\s*\d+(?:\.\d+)?)*\s*mls?\b",
                 re.IGNORECASE)
# "PO attempts x 3; intake of 50%, 25%, & 80%": one percentage of the ordered feed per bottle.
_PERCENTS = re.compile(r"\d+(?:\.\d+)?\s*%(?:\s*(?:,\s*(?:&|and\b)?|&|and\b)\s*\d+(?:\.\d+)?\s*%)*")
_ATTEMPTS = re.compile(r"\battempt(?:s|ed)?\s*x\s*(\d+)\b", re.IGNORECASE)
SHIFT_START = timedelta(hours=7, minutes=30)  # between the end of a shift and the first notes of the next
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
    percents: list[float] = field(default_factory=list)  # as written, when the mL are worked out
    feed_ml: float | None = None  # the ordered feed they are percentages of
    earlier: "Bottles | None" = None  # the shift before, when its bottles are separate ones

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


def _amounts(quote: str) -> list[float]:
    return [float(n) for m in _ML.finditer(quote) for n in _NUM.findall(m[0])]


def _shift_no(at: datetime, tz: str) -> tuple[date, int]:
    """The 12-hour nursing shift an instant falls in, as something that sorts by time."""
    here = at.astimezone(ZoneInfo(tz)).replace(tzinfo=None) - SHIFT_START
    return here.date(), here.hour // 12


def bottle_percents(text: str) -> list[float]:
    """The percentage of each bottle, only when the sentence counts the attempts and gives one for
    each. A share of a shift or a day ("9% in 12 hours") is not a bottle."""
    for sentence in re.split(r"\.(?=\s|$)|\n", text):
        tries, listed = _ATTEMPTS.search(sentence), _PERCENTS.findall(sentence)
        if tries is None or len(listed) != 1 or not _BOTTLE_WORDS.search(sentence):
            continue
        found = [float(n) for n in _NUM.findall(listed[0])]
        if len(found) == int(tries[1]) and max(found) <= 100 and any(found):
            return found
    return []


def _percent_bottles(conn: sqlite3.Connection, key: str, now: datetime) -> dict[tuple[datetime, str, str], Bottles]:
    """Nurse notes of the last 24 hours that give their bottles as percentages of the feed ordered
    when the note was written."""
    out = {}
    for r in conn.execute(
        "SELECT n.doc_id, n.written_at AS at, n.text FROM notes n JOIN visits v USING (patient_key, doc_id)"
        " WHERE patient_key=? AND v.role='nurse' AND n.text LIKE '%attempt%'", (key,)
    ):
        at = _instant(r["at"])
        if at is None or not now - BOTTLES_MAX_AGE <= at <= now:
            continue
        percents = bottle_percents(r["text"])
        sizes = [
            (when, float(o["volume_ml"])) for o in conn.execute(
                "SELECT at, volume_ml FROM feeding_orders WHERE patient_key=? AND volume_ml IS NOT NULL", (key,))
            if (when := _instant(o["at"])) is not None and at - ORDER_MAX_AGE <= when <= at
        ]
        if percents and sizes:
            ml = max(sizes)[1]
            out[(at, r["doc_id"], r["at"])] = Bottles(
                [ml * p / 100 for p in percents], r["at"], r["doc_id"], percents, ml)
    return out


def latest_bottles(conn: sqlite3.Connection, key: str, now: datetime, tz: str | None = None) -> Bottles | None:
    """The bottles of the newest note that states any, if written in the last 24 hours. Amounts of
    different notes are never added: a therapist and a nurse often describe the same bottle.

    A list such as "22 ml, 7 ml, 7 ml, and 22 ml" is read from the words, because equal amounts
    may be stored once; a sentence that also names another amount keeps the stored ones.

    With `tz`, `earlier` holds the bottles of the shift before the newest note's shift: those are
    other bottles, so a single later one does not hide them."""
    by_note: dict[tuple[datetime, str, str], dict[str, list[float]]] = {}
    for r in conn.execute(
        "SELECT at, doc_id, volume_ml, route, quote FROM feeds WHERE patient_key=? AND at IS NOT NULL"
        " AND volume_ml IS NOT NULL ORDER BY rowid", (key,)
    ):
        at = _instant(r["at"])
        if at is None or not now - BOTTLES_MAX_AGE <= at <= now or not is_bottle(r["route"], r["quote"]):
            continue
        by_note.setdefault((at, r["doc_id"], r["at"]), {}).setdefault(r["quote"] or "", []).append(r["volume_ml"])
    worked_out = _percent_bottles(conn, key, now)
    notes = {*by_note, *worked_out}
    if not notes:
        return None

    def read(note) -> Bottles:
        if note not in by_note:
            return worked_out[note]
        volumes: list[float] = []
        for quote, stored in by_note[note].items():
            said = _amounts(quote)
            volumes += said if set(stored) <= set(said) and not _OTHER_AMOUNT.search(quote) else stored
        return Bottles(volumes, note[2], note[1])

    newest = max(notes)
    latest = read(newest)
    if tz is not None:
        shift = {n: _shift_no(n[0], tz) for n in notes}
        before = max((s for s in shift.values() if s < shift[newest]), default=None)
        if before is not None:
            found = [read(n) for n in sorted(notes) if shift[n] == before]
            latest = replace(latest, earlier=max(found, key=lambda b: b.total_ml))
    return latest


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
