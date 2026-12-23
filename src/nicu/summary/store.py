"""Persistent summaries table (never cleared by rebuilds; one row per patient and local day)."""

import sqlite3
from dataclasses import dataclass

from nicu.summary.schema import InvalidSummary, SummaryFacts, parse_summary

STATUSES = ("ok", "refused", "truncated", "invalid", "api_error")


@dataclass(frozen=True)
class SummaryRow:
    patient_key: str
    local_date: str  # YYYY-MM-DD in the configured zone
    model: str
    prompt_version: str
    status: str
    summary_json: str | None
    through_note_at: str | None
    input_tokens: int | None
    output_tokens: int | None
    usd: float | None
    created_at: str
    attempts: int | None = 1
    since_at: str | None = None  # "what changed" counts from here (UTC ISO)
    drops_json: str | None = None  # guard drop counts by reason, non-zero ones only

    def __repr__(self) -> str:  # summary_json is model output about a patient: never shown
        return (f"SummaryRow(patient_key={self.patient_key!r}, local_date={self.local_date!r}, "
                f"status={self.status!r})")

    __str__ = __repr__


@dataclass(frozen=True)
class StoredSummary:
    row: SummaryRow
    facts: SummaryFacts | None  # parsed for ok rows, else None

    @property
    def local_date(self) -> str:
        return self.row.local_date

    @property
    def status(self) -> str:
        return self.row.status

    @property
    def attempts(self) -> int | None:
        return self.row.attempts

    @property
    def through_note_at(self) -> str | None:
        return self.row.through_note_at

    @property
    def created_at(self) -> str:
        return self.row.created_at


_COLS = ("patient_key, local_date, model, prompt_version, status, summary_json, "
         "through_note_at, input_tokens, output_tokens, usd, created_at, attempts, since_at, drops_json")


def save(conn: sqlite3.Connection, row: SummaryRow) -> None:
    """Insert, or replace the row of the same patient and local day."""
    if row.status not in STATUSES:
        raise ValueError("unknown summary status")
    with conn:
        conn.execute(
            f"INSERT OR REPLACE INTO summaries ({_COLS}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (row.patient_key, row.local_date, row.model, row.prompt_version, row.status,
             row.summary_json, row.through_note_at, row.input_tokens, row.output_tokens,
             row.usd, row.created_at, row.attempts, row.since_at, row.drops_json),
        )


def _stored(r: sqlite3.Row) -> StoredSummary | None:
    row = SummaryRow(*(r[c.strip()] for c in _COLS.split(",")))
    facts = None
    if row.status == "ok":
        try:
            facts = parse_summary(row.summary_json or "")
        except InvalidSummary:
            return None  # a corrupt ok row is never shown
    return StoredSummary(row, facts)


def latest(conn: sqlite3.Connection, key: str) -> StoredSummary | None:
    """The newest readable `ok` row for this patient."""
    rows = conn.execute(
        f"SELECT {_COLS} FROM summaries WHERE patient_key=? AND status='ok' "
        "ORDER BY local_date DESC, created_at DESC",
        (key,),
    )
    for r in rows:
        got = _stored(r)
        if got is not None:
            return got
    return None


def previous(conn: sqlite3.Connection, key: str, local_date: str) -> tuple[str, str] | None:
    """(local_date, through_note_at) of the newest ok summary of an earlier day. "New" starts at
    that time."""
    r = conn.execute(
        "SELECT local_date, through_note_at FROM summaries WHERE patient_key=? AND status='ok' "
        "AND local_date<? AND through_note_at IS NOT NULL ORDER BY local_date DESC LIMIT 1",
        (key, local_date),
    ).fetchone()
    return (r["local_date"], r["through_note_at"]) if r else None


def today_row(conn: sqlite3.Connection, key: str, local_date: str) -> StoredSummary | None:
    """This day's row of any status (None when there is none)."""
    r = conn.execute(
        f"SELECT {_COLS} FROM summaries WHERE patient_key=? AND local_date=?", (key, local_date)
    ).fetchone()
    return _stored(r) if r else None
