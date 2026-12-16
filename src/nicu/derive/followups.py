"""Follow-up items from flagged labs, note events and a computed weight rule.

Labels are built only from fixed tables and a sanitized lab display name; quote text
lives on FollowUp.quote (note items only) and never enters a label. Review state is in
followup_review, which no rebuild clears, so dedupe keys must be stable:

- lab:<resource_id>
- note:<patient_key>:<local date>:<category>   (one item per day per category; stable
  across amendments because it does not use doc_id or doc_version)
- calc:<patient_key>:weight_down:<local date the decline run started>

followup_review is keyed by dedupe_key alone, so note and calc keys carry the patient key
to keep twins apart.
"""

import re
import sqlite3
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Literal

from nicu.derive.growth import daily_points
from nicu.derive.timeutil import local_day, today

REVIEWED_VISIBLE_DAYS = 3
WEIGHT_DOWN_MIN_POINTS = (
    3  # three days, each lower than the previous = down two days in a row
)

CATEGORY_LABELS: dict[str, str] = {
    "respiratory_change": "Breathing support changed",
    "infection_workup": "Infection workup mentioned",
    "antibiotics": "Antibiotics mentioned",
    "medication_change": "Medication changed",
    "transfusion": "Transfusion mentioned",
    "new_diagnosis": "New diagnosis mentioned",
    "procedure": "Procedure mentioned",
    "imaging_result": "Imaging result mentioned",
    "test_planned": "Test planned",
    "family_meeting": "Family meeting mentioned",
    "discharge_planning": "Discharge planning mentioned",
    "phototherapy": "Phototherapy mentioned",
    "other": "Note flagged for follow-up",
}

_FLAG_WORD = {"H": "high", "HH": "high", "L": "low", "LL": "low", "A": "abnormal"}
_SAFE_NAME = re.compile(r"[A-Za-z0-9 ,/&()\-.]{1,60}")
_NO_NAME = "(name unavailable)"


@dataclass(frozen=True)
class FollowUp:
    dedupe_key: str
    source: Literal["lab", "note", "computed"]
    category: str
    label: str
    at: str
    source_ref: str
    quote: str | None
    reviewed: bool
    reviewed_by: str | None
    reviewed_at: str | None


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


def _lab_items(conn: sqlite3.Connection, key: str) -> list[FollowUp]:
    out = []
    rows = conn.execute(
        "SELECT resource_id, code, name, flag, at FROM labs "
        "WHERE patient_key=? AND flag IN ('H','HH','L','LL','A') ORDER BY at",
        (key,),
    )
    for r in rows:
        ref = r["resource_id"] or f"{r['code']}@{r['at']}"
        name = r["name"] if r["name"] and _SAFE_NAME.fullmatch(r["name"]) else _NO_NAME
        out.append(
            FollowUp(
                f"lab:{ref}", "lab", "lab_flag",
                f"Lab flagged {_FLAG_WORD[r['flag']]}: {name}",
                r["at"], ref, None, False, None, None,
            )
        )  # fmt: skip
    return out


def _note_items(conn: sqlite3.Connection, key: str, tz: str) -> list[FollowUp]:
    best: dict[tuple, sqlite3.Row] = {}
    rows = conn.execute(
        "SELECT doc_id, at, category, quote FROM note_events "
        "WHERE patient_key=? AND needs_followup=1 AND at IS NOT NULL AND category IS NOT NULL "
        "ORDER BY at, doc_id",
        (key,),
    )
    for r in rows:
        best[(local_day(r["at"], tz), r["category"])] = r  # latest note of the day wins
    out = []
    for (day, cat), r in best.items():
        label = CATEGORY_LABELS.get(cat, CATEGORY_LABELS["other"])
        out.append(
            FollowUp(
                f"note:{key}:{day.isoformat()}:{cat}", "note", cat, label,
                r["at"], r["doc_id"], r["quote"], False, None, None,
            )
        )  # fmt: skip
    return out


def _weight_items(
    conn: sqlite3.Connection, key: str, tz: str, now: datetime
) -> list[FollowUp]:
    pts = daily_points(conn, key, "weight_g", tz, today(now, tz))
    run = 1  # length of the trailing strictly-decreasing run
    for i in range(len(pts) - 1, 0, -1):
        if pts[i].value < pts[i - 1].value:
            run += 1
        else:
            break
    if run < WEIGHT_DOWN_MIN_POINTS:
        return []
    start, last = pts[-run], pts[-1]
    day = local_day(start.at, tz).isoformat()
    return [
        FollowUp(
            f"calc:{key}:weight_down:{day}", "computed", "weight_down",
            "Weight down two days in a row", last.at, "growth", None, False, None, None,
        )
    ]  # fmt: skip


def compute(
    conn: sqlite3.Connection, key: str, tz: str, now: datetime
) -> list[FollowUp]:
    """All follow-ups for a patient, newest first, with review state applied.

    Old unreviewed items are still returned; visibility policy belongs to the caller.
    """
    items = (
        _lab_items(conn, key)
        + _note_items(conn, key, tz)
        + _weight_items(conn, key, tz, now)
    )
    review = {
        r["dedupe_key"]: r
        for r in conn.execute(
            "SELECT dedupe_key, reviewed_by, reviewed_at FROM followup_review WHERE patient_key=?",
            (key,),
        )
    }
    out = []
    for it in items:
        r = review.get(it.dedupe_key)
        if r is not None:
            it = replace(
                it,
                reviewed=True,
                reviewed_by=r["reviewed_by"],
                reviewed_at=r["reviewed_at"],
            )
        out.append(it)
    out.sort(key=lambda i: (i.at, i.dedupe_key), reverse=True)
    return out


def mark_reviewed(
    conn: sqlite3.Connection, dedupe_key: str, patient_key: str, by: str, at: datetime
) -> None:
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO followup_review (dedupe_key, patient_key, reviewed_by, "
            "reviewed_at) VALUES (?,?,?,?)",
            (dedupe_key, patient_key, by, _utc(at).isoformat()),
        )


def visible(items: list[FollowUp], now: datetime) -> list[FollowUp]:
    """Drop items reviewed more than 3 days ago. Unreviewed items always stay."""
    cutoff = _utc(now) - timedelta(days=REVIEWED_VISIBLE_DAYS)
    return [
        i for i in items
        if not i.reviewed or i.reviewed_at is None or _utc(datetime.fromisoformat(i.reviewed_at)) >= cutoff
    ]  # fmt: skip
