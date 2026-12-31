"""The verified timeline for the whole stay: one compact line per item.

Built only from derived tables (measurements, feeding orders, intakes, IDFS, oral totals, bed
and caffeine changes, brady day flags, respiratory support, flagged labs, note events). Raw note text never appears; the
only free text is a note event's quote, which the extraction guard already verified.
Items are ordered by (day, kind, ref); refs are unique and stable across rebuilds.
"""

import sqlite3
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from nicu.derive import brady, followups, growth
from nicu.derive.intaketable import tables
from nicu.derive.pathhome import CHARTING_ROLES, covered_day
from nicu.derive.timeutil import local_day, today

__all__ = ["TimelineItem", "build_timeline"]


@dataclass(frozen=True)
class TimelineItem:
    ref: str
    day: date
    kind: str
    text: str
    at: str = ""  # when it was charted or first written ("" for day-long items)
    last_day: date | None = None  # events: the last day a note repeated it
    latest: bool = False  # the newest item of its kind (labs: of its test)


def _num(v: float) -> str:
    return f"{v:,.1f}".rstrip("0").rstrip(".") if v != int(v) else f"{int(v):,}"


def _compact(text: str | None) -> str:
    return " ".join((text or "").split())


def _words(value: str | None) -> str:
    return (value or "").replace("_", " ")


def _latest_per_day(conn, table: str, cols: str, key: str, tz: str, end: date, extra: str = ""):
    """{local day: row} with the latest `at` of each day (ties: greatest doc_id)."""
    out: dict[date, sqlite3.Row] = {}
    for r in conn.execute(
        f"SELECT {cols}, at, doc_id FROM {table} WHERE patient_key=? AND at IS NOT NULL {extra}"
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
                               f"{label} {_num(p.value)} {unit}", p.at)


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
            yield TimelineItem(f"order:{day}", day, "order", "Feeding order: " + ", ".join(parts), r["at"])
    for day, r in _latest_per_day(conn, "intakes", "total_ml, ml_per_kg", key, tz, end).items():
        parts = []
        if r["total_ml"] is not None:
            parts.append(f"{_num(r['total_ml'])} mL in 24 h")
        if r["ml_per_kg"] is not None:
            parts.append(f"{_num(r['ml_per_kg'])} mL/kg")
        if parts:
            yield TimelineItem(f"intake:{day}", day, "intake", "Intake: " + ", ".join(parts), r["at"])
    for day, r in _latest_per_day(conn, "idfs_scores", "readiness, quality", key, tz, end).items():
        parts = [f"{n} {r[n]}" for n in ("readiness", "quality") if r[n] is not None]
        if parts:
            yield TimelineItem(f"idfs:{day}", day, "idfs", "IDFS " + ", ".join(parts), r["at"])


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
        elif flag == brady.FLAG_STANDING:
            text = "occasional bradycardia events mentioned, no count or time"
        elif flag == brady.FLAG_NONE_PARTIAL:
            text = "no bradycardia events reported for part of the day"
        else:
            text = "bradycardia events reported, count not stated"
        if brady.day_helped(inner, day):
            text += "; at least one needed help"
        yield TimelineItem(f"brady:{day}", day, "brady", text[0].upper() + text[1:])


def _resp(conn, key, tz, end):
    previous = None
    for day, r in sorted(_latest_per_day(conn, "resp_support", "mode", key, tz, end).items()):
        mode = r["mode"]
        if not mode or mode == "not_stated" or mode == previous:
            continue  # only changes are listed
        previous = mode
        yield TimelineItem(f"resp:{day}", day, "resp", "Breathing support: " + _words(mode), r["at"])


def _oral(conn, key, tz, now, end):
    """The share by mouth of each 7 AM to 7 AM day, on the morning it ended, from the same source
    order as the pages (nicu.derive.pathhome): the doctors' table, a stated 24 h figure, then a
    line without a period, which is rounded."""
    found: dict[date, tuple[tuple, str, str]] = {}  # day -> (rank, text, at)

    def add(covered: date, rank: tuple, text: str, at: str) -> None:
        day = covered + timedelta(days=1)
        if day <= end and (day not in found or rank >= found[day][0]):
            found[day] = (rank, text, at)

    for r in conn.execute(
        "SELECT volume_ml, percent, period, quote, at FROM oral_totals WHERE patient_key=? AND at IS NOT NULL"
        " AND period != 'shift' ORDER BY at, doc_id, rowid", (key,),
    ):
        stated = r["period"] == "24h"
        parts = [("" if stated else "about ") + f"{_num(r['percent'])}%"] if r["percent"] is not None else []
        if r["volume_ml"] is not None:
            parts.append(f"{_num(r['volume_ml'])} mL in 24 h")
        if parts:
            add(covered_day(r["at"], tz, r["quote"] or ""), (stated, r["percent"] is not None),
                ", ".join(parts), r["at"])
    for day, t in tables(conn, key, tz, now).days.items():
        whole = round(t.percent)
        share = _num(t.percent) if whole in (0, 100) else str(whole)
        add(day, (2, True), f"{share}%, {_num(t.by_mouth_ml)} of {_num(t.total_ml)} mL in the 24 h to 7 AM", t.at)
    for day, (_, text, at) in found.items():
        yield TimelineItem(f"oral:{day}", day, "oral", "By mouth: " + text, at)


def _care(conn, key, tz, end):
    """Bed and caffeine changes as doctors and nurses state them."""
    roles = dict(conn.execute("SELECT doc_id, role FROM visits WHERE patient_key=?", (key,)).fetchall())
    previous: dict[str, str] = {}
    for r in conn.execute(
        "SELECT kind, value, at, doc_id FROM care_status WHERE patient_key=? AND at IS NOT NULL "
        "AND value IS NOT NULL AND value != 'not_stated' ORDER BY at, doc_id, rowid", (key,),
    ).fetchall():
        day = local_day(r["at"], tz)
        if day > end or roles.get(r["doc_id"]) not in CHARTING_ROLES or previous.get(r["kind"]) == r["value"]:
            continue
        previous[r["kind"]] = r["value"]
        name, label = ("bed", "Bed") if r["kind"] == "crib" else ("caffeine", "Caffeine")
        yield TimelineItem(f"{name}:{day}", day, name, f"{label}: {_words(r['value'])}", r["at"])


def _events(conn, key, tz, end):
    found: dict[str, TimelineItem] = {}
    for r in conn.execute(
        "SELECT at, doc_id, category, quote FROM note_events WHERE patient_key=? "
        "AND at IS NOT NULL AND category IS NOT NULL AND quote IS NOT NULL ORDER BY at, doc_id, rowid",
        (key,),
    ):
        day = local_day(r["at"], tz)
        ref = f"event:{r['category']}:{followups.quote_key(r['quote'])}"
        if day > end:
            continue
        if ref in found:  # copy-forward text repeated in later notes is one event
            found[ref] = replace(found[ref], last_day=day)
            continue
        label = followups.CATEGORY_LABELS.get(r["category"], followups.CATEGORY_LABELS["other"])
        found[ref] = TimelineItem(ref, day, "event", f'{label}: "{_compact(r["quote"])}"', r["at"], day)
    yield from found.values()


def _labs(conn, key, tz, end):
    """Per test: the latest value (flagged or not) and every earlier flagged value.

    So the model can see "flagged Dec 9, normal Dec 14" and never present the old value as
    current. Tests are told apart by code (name when there is no code).
    """
    marks = followups._LAB_FLAGS
    rows = []
    for r in conn.execute(
        "SELECT resource_id, code, name, value, value_text, unit, flag, at FROM labs "
        "WHERE patient_key=? AND at IS NOT NULL ORDER BY at, rowid",
        (key,),
    ):
        if local_day(r["at"], tz) <= end:
            rows.append(r)
    latest: dict[str, sqlite3.Row] = {}
    for r in rows:
        latest[r["code"] or r["name"] or ""] = r
    for r in rows:
        is_latest = latest[r["code"] or r["name"] or ""] is r
        flagged = r["flag"] in marks
        if not (is_latest or flagged):
            continue
        day = local_day(r["at"], tz)
        name = r["name"] if r["name"] and followups._SAFE_NAME.fullmatch(r["name"]) else "Lab"
        value = _num(r["value"]) if r["value"] is not None else _compact(r["value_text"])
        unit = r["unit"] if r["unit"] and followups._SAFE_NAME.fullmatch(r["unit"]) else ""
        note = f"flag {r['flag']}" if flagged else "not flagged"
        if is_latest:
            note += ", latest for this test"
        yield TimelineItem(f"lab:{r['resource_id'] or (r['code'] or '') + '@' + r['at']}", day,
                           "lab", f"{name} {value} {unit}".strip() + f" ({note})", r["at"], None, is_latest)


def build_timeline(conn: sqlite3.Connection, key: str, tz: str, now: datetime) -> list[TimelineItem]:
    end = today(now, tz)
    items: dict[str, TimelineItem] = {}
    for gen in (_measure(conn, key, tz, end), _feeding(conn, key, tz, end),
                _brady(conn, key, tz, now, end), _resp(conn, key, tz, end),
                _oral(conn, key, tz, now, end),
                _care(conn, key, tz, end), _events(conn, key, tz, end), _labs(conn, key, tz, end)):
        for item in gen:
            items.setdefault(item.ref, item)
    newest = {i.kind: i for i in sorted(items.values(), key=lambda i: (i.day, i.at))
              if i.kind not in ("event", "lab", "brady")}
    for i in newest.values():
        items[i.ref] = replace(i, latest=True)
    return sorted(items.values(), key=lambda i: (i.day, i.kind, i.ref))
