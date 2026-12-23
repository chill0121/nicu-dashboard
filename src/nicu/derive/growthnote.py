"""The growth percentiles the dietitian wrote, with the chart they used. Read straight from the
note text (a fixed template), so no model is involved and nothing is inferred."""

import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime

from nicu.derive.feeding import _instant

_CHART = re.compile(r"Growth\s+Chart:\s*(Fenton(?:\s+20\d\d)?)", re.IGNORECASE)
_DATE = re.compile(r"Measurements\s+Date:\s*(\d{1,2})/(\d{1,2})\b", re.IGNORECASE)
_PART = r"\b{}/Age\s*%tile:\s*([<>]?)\s*(\d{{1,2}}(?:\.\d+)?)\s*%ile"
_PARTS = {n: re.compile(_PART.format(w), re.IGNORECASE)
          for n, w in (("weight", "Weight"), ("length", "Length"), ("head", "HC"))}


@dataclass(frozen=True)
class NotedPercentiles:
    chart: str
    weight: float | None
    length: float | None
    head: float | None
    measured: date | None
    at: str
    doc_id: str


def _measured(text: str, written: datetime) -> date | None:
    m = _DATE.search(text)
    if not m:
        return None
    for year in (written.year, written.year - 1):
        try:
            day = date(year, int(m[1]), int(m[2]))
        except ValueError:
            return None
        if day <= written.date():
            return day
    return None


def _value(m: re.Match | None) -> float | None:
    """The number; ">99" and "<1" move half a point out, so they never read as the number itself."""
    return None if m is None else float(m[2]) + {">": 0.5, "<": -0.5}.get(m[1], 0)


def noted_history(conn: sqlite3.Connection, key: str, now: datetime) -> list[NotedPercentiles]:
    """One entry per measurement day, oldest first, from dietitian notes up to `now` that name
    the chart and give a percentile. The newest note about a day wins."""
    found = []
    for r in conn.execute(
        "SELECT n.doc_id, n.written_at, n.text FROM notes n JOIN visits v USING (patient_key, doc_id) "
        "WHERE patient_key=? AND v.role='dietitian' AND n.text LIKE '%tile%'", (key,),
    ):
        at, text = _instant(r["written_at"]), r["text"]
        chart = _CHART.search(text)
        got = {n: _value(rx.search(text)) for n, rx in _PARTS.items()}
        if at is not None and at <= now and chart and any(v is not None for v in got.values()):
            name = " ".join(chart[1].split())
            found.append((at, r["doc_id"], NotedPercentiles(
                name, **got, measured=_measured(text, at), at=r["written_at"], doc_id=r["doc_id"])))
    by_day = {p.measured or at.date(): p for at, _, p in sorted(found, key=lambda x: x[:2])}
    return [by_day[d] for d in sorted(by_day)]
