"""The verified timeline for the whole stay: one compact line per item.

Built only from derived tables (measurements, feeding orders, intakes, IDFS, brady day
flags, respiratory support, flagged labs, note events). Raw note text never appears; the
only free text is a note event's quote, which the extraction guard already verified.
Items are ordered by (day, kind, ref); refs are unique and stable across rebuilds.
"""

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime

from nicu.derive import brady, followups, growth
from nicu.derive.timeutil import local_day, today

__all__ = ["TimelineItem", "build_timeline"]


@dataclass(frozen=True)
class TimelineItem:
    ref: str
    day: date
    kind: str
    text: str


def _num(v: float) -> str:
    return f"{v:,.1f}".rstrip("0").rstrip(".") if v != int(v) else f"{int(v):,}"


def _compact(text: str | None) -> str:
    return " ".join((text or "").split())


def _words(value: str | None) -> str:
    return (value or "").replace("_", " ")


def _latest_per_day(conn, table: str, cols: str, key: str, tz: str, end: date):
    """{local day: row} with the latest `at` of each day (ties: greatest doc_id)."""
    out: dict[date, sqlite3.Row] = {}
    for r in conn.execute(
        f"SELECT {cols}, at, doc_id FROM {table} WHERE patient_key=? AND at IS NOT NULL "
        "ORDER BY at, doc_id, rowid",
        (key,),
    ):
        day = local_day(r["at"], tz)
        if day <= end:
            out[day] = r
    return out


def _measure(conn, key, tz, end):
    for kind, prefix, label, unit in (("weight_g", "wt", "Weight", "g"),
                                      ("length_cm", "len", "Length", "cm"),
                                      ("head_cm", "head", "Head circumference", "cm")):
        for p in growth.daily_points(conn, key, kind, tz, end):
            day = local_day(p.at, tz)
            yield TimelineItem(f"{prefix}:{day}", day, "weight" if prefix == "wt" else prefix,
                               f"{label} {_num(p.value)} {unit}")


def _feeding(conn, key, tz, end):
    for day, r in _latest_per_day(
        conn, "feeding_orders",
        "cal_per_oz, milk, fortifier, route, volume_ml, duration_min, ml_per_kg_day,"
        " interval_hours", key, tz, end,
    ).items():
        parts = []
        if r["cal_per_oz"] is not None:
            parts.append(f"{_num(r['cal_per_oz'])} cal/oz")
        for name in ("milk", "fortifier", "route"):
            if r[name] and r[name] != "not_stated":
                parts.append(_words(r[name]) + (" fortifier" if name == "fortifier" else ""))
        if r["volume_ml"] is not None:
            parts.append(f"{_num(r['volume_ml'])} mL per feed")
        if r["interval_hours"] is not None:
            parts.append(f"every {_num(r['interval_hours'])} h")
        if r["ml_per_kg_day"] is not None:
            parts.append(f"{_num(r['ml_per_kg_day'])} mL/kg/day")
        if parts:
            yield TimelineItem(f"order:{day}", day, "order", "Feeding order: " + ", ".join(parts))
    for day, r in _latest_per_day(conn, "intakes", "total_ml, ml_per_kg", key, tz, end).items():
        parts = []
        if r["total_ml"] is not None:
            parts.append(f"{_num(r['total_ml'])} mL in 24 h")
        if r["ml_per_kg"] is not None:
            parts.append(f"{_num(r['ml_per_kg'])} mL/kg")
        if parts:
            yield TimelineItem(f"intake:{day}", day, "intake", "Intake: " + ", ".join(parts))
    for day, r in _latest_per_day(conn, "idfs_scores", "readiness, quality", key, tz, end).items():
        parts = [f"{n} {r[n]}" for n in ("readiness", "quality") if r[n] is not None]
        if parts:
            yield TimelineItem(f"idfs:{day}", day, "idfs", "IDFS " + ", ".join(parts))


def _brady(conn, key, tz, now, end):
    _notes, rows, inner = brady.trace(conn, key, tz, now)
    days = {n.day for n in _notes.values()} | {r.day for r in rows if r.day is not None}
    for day in sorted(d for d in days if d <= end):
        flag, count = brady.day_flag(inner, day)
        if flag == brady.FLAG_NOT_STATED:
            continue
        if flag == brady.FLAG_COUNT:
            text = f"{count} bradycardia event" + ("" if count == 1 else "s")
        elif flag == brady.FLAG_NONE:
            text = "no bradycardia events reported"
        elif flag == brady.FLAG_NONE_PARTIAL:
            text = "no bradycardia events reported for part of the day"
        else:
            text = "bradycardia events reported, count not stated"
        yield TimelineItem(f"brady:{day}", day, "brady", text[0].upper() + text[1:])


def _resp(conn, key, tz, end):
    previous = None
    for day, r in sorted(_latest_per_day(conn, "resp_support", "mode", key, tz, end).items()):
        mode = r["mode"]
        if not mode or mode == "not_stated" or mode == previous:
            continue  # only changes are listed
        previous = mode
        yield TimelineItem(f"resp:{day}", day, "resp", "Breathing support: " + _words(mode))


def _events(conn, key, tz, end):
    seen: set[str] = set()
    for r in conn.execute(
        "SELECT at, doc_id, category, quote FROM note_events WHERE patient_key=? "
        "AND at IS NOT NULL AND category IS NOT NULL AND quote IS NOT NULL ORDER BY at, doc_id, rowid",
        (key,),
    ):
        day = local_day(r["at"], tz)
        ref = f"event:{r['category']}:{followups.quote_key(r['quote'])}"
        if day > end or ref in seen:
            continue  # copy-forward text repeated in later notes is one event
        seen.add(ref)
        label = followups.CATEGORY_LABELS.get(r["category"], followups.CATEGORY_LABELS["other"])
        yield TimelineItem(ref, day, "event", f'{label}: "{_compact(r["quote"])}"')


def _labs(conn, key, tz, end):
    marks = ",".join("?" * len(followups._LAB_FLAGS))
    for r in conn.execute(
        "SELECT resource_id, code, name, value, value_text, unit, flag, at FROM labs "
        f"WHERE patient_key=? AND flag IN ({marks}) ORDER BY at, rowid",
        (key, *followups._LAB_FLAGS),
    ):
        day = local_day(r["at"], tz)
        if day > end:
            continue
        name = r["name"] if r["name"] and followups._SAFE_NAME.fullmatch(r["name"]) else "Lab"
        value = _num(r["value"]) if r["value"] is not None else _compact(r["value_text"])
        unit = r["unit"] if r["unit"] and followups._SAFE_NAME.fullmatch(r["unit"]) else ""
        yield TimelineItem(f"lab:{r['resource_id'] or r['code'] + '@' + r['at']}", day, "lab",
                           f"{name} {value} {unit}".strip() + f" (flag {r['flag']})")


def build_timeline(conn: sqlite3.Connection, key: str, tz: str, now: datetime) -> list[TimelineItem]:
    end = today(now, tz)
    items: dict[str, TimelineItem] = {}
    for gen in (_measure(conn, key, tz, end), _feeding(conn, key, tz, end),
                _brady(conn, key, tz, now, end), _resp(conn, key, tz, end),
                _events(conn, key, tz, end), _labs(conn, key, tz, end)):
        for item in gen:
            items.setdefault(item.ref, item)
    return sorted(items.values(), key=lambda i: (i.day, i.kind, i.ref))
