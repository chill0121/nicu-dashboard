"""Tube feed lengths a doctor's plan gives with a date ("Feeds over 45 min on 3/18").

The order copied into the same note can lag behind the plan. order_minutes says when the plan is
the newer of the two: the order still shows the length in force before the plan's date, and no
nurse has written that length after it.
"""

import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime

from nicu.derive.brady import parse_event_date
from nicu.derive.feeding import _instant
from nicu.derive.timeutil import local_day

DOCTORS = ("physician_neonatology", "physician_other")
_DATED = re.compile(r"\b(\d{2,3})\s*min(?:ute)?s?\s+(?:feeds?\s+)?(?:on\s+)?(\d{1,2}/\d{1,2}(?:/\d{2,4})?)(?![\d/])",
                    re.IGNORECASE)
_UNSURE = re.compile(r"\b(consider|if|may|might|could|when|would)\b", re.IGNORECASE)


@dataclass(frozen=True)
class DatedLength:
    day: date
    minutes: float
    at: datetime
    doc_id: str


def dated_lengths(conn: sqlite3.Connection, key: str, tz: str, now: datetime) -> list[DatedLength]:
    """One entry per stated date, oldest first; the newest note about a date wins."""
    by_day: dict[date, DatedLength] = {}
    found = []
    for r in conn.execute(
        "SELECT n.doc_id, n.written_at, n.text FROM notes n JOIN visits v USING (patient_key, doc_id) "
        "WHERE patient_key=? AND v.role IN (?,?) AND n.text LIKE '%min%'", (key, *DOCTORS),
    ):
        at = _instant(r["written_at"])
        if at is not None and at <= now:
            found.append((at, r["doc_id"], r["text"]))
    for at, doc, text in sorted(found):
        for line in text.splitlines():
            if "feed" not in line.lower():
                continue
            for m in _DATED.finditer(line):
                day = parse_event_date(m[2], local_day(at.isoformat(), tz))
                if day is not None and not _UNSURE.search(line[:m.start()]):
                    by_day[day] = DatedLength(day, float(m[1]), at, doc)
    return [by_day[d] for d in sorted(by_day)]


def order_minutes(conn: sqlite3.Connection, key: str, tz: str, now: datetime, doc_id: str,
                  minutes: float) -> DatedLength | None:
    """The dated plan that replaces the length in this note's order, or None to keep the order."""
    row = conn.execute("SELECT at FROM feeding_orders WHERE patient_key=? AND doc_id=? AND at IS NOT NULL",
                       (key, doc_id)).fetchone()
    if row is None:
        return None
    here = local_day(row["at"], tz)
    plans = [p for p in dated_lengths(conn, key, tz, now) if p.day <= here]
    if not plans or plans[-1].minutes == minutes:
        return None
    plan = plans[-1]
    before = _last_length(conn, "feeding_orders", key, tz, now, DOCTORS, lambda d: d < plan.day)
    nursed = _last_length(conn, "feeds", key, tz, now, ("nurse",), lambda d: d > plan.day)
    return None if (before is not None and before != minutes) or nursed == minutes else plan


def _last_length(conn, table: str, key: str, tz: str, now: datetime, roles, wanted) -> float | None:
    best = None
    for r in conn.execute(
        f"SELECT t.at, t.duration_min AS mins, v.role FROM {table} t JOIN visits v USING (patient_key, doc_id) "
        "WHERE patient_key=? AND t.at IS NOT NULL AND t.duration_min IS NOT NULL", (key,),
    ):
        at = _instant(r["at"])
        if at is None or at > now or r["role"] not in roles or not wanted(local_day(r["at"], tz)):
            continue
        if best is None or at > best[0]:
            best = (at, float(r["mins"]))
    return best[1] if best else None
