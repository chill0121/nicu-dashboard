"""Guards for scheduled runs: is the data fresh, does a patient need to log in, is a summary due.

Read-only queries over the stored runs and summaries. Return values are booleans and
fixed reason strings; nothing here prints or returns patient values.
"""

import sqlite3
from datetime import UTC, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

from nicu.extract.runner import pending_notes
from nicu.summary.inputs import build_inputs
from nicu.summary.runner import skip_reason

SUMMARY_START = time(7, 30)  # local time of the first summary slot
SUMMARY_WAIT_UNTIL = time(10, 30)  # a due summary waits for fresh data until this local time
PIPELINE_STALE_MINUTES = 110  # a pipeline run younger than this makes the data fresh

# Reasons summary_due can return (a fixed set, safe to print).
DUE = "due"
TOO_EARLY = "too_early"
EXISTS = "exists"
NO_NEW_NOTES = "no_new_notes"
REASONS = (DUE, TOO_EARLY, EXISTS, NO_NEW_NOTES)


NOTICE_NO_KEY = "no_api_key"  # the last scheduled run skipped extraction: no usable API key


def set_notice(conn: sqlite3.Connection, kind: str, on: bool, now: datetime) -> None:
    """Record (on) or clear (off) a fixed-kind run notice. Never raises on a missing table."""
    try:
        with conn:
            if on:
                conn.execute(
                    "INSERT OR REPLACE INTO run_notices (kind, set_at) VALUES (?, ?)",
                    (kind, _utc(now).isoformat()),
                )
            else:
                conn.execute("DELETE FROM run_notices WHERE kind=?", (kind,))
    except sqlite3.OperationalError:
        pass


def has_notice(conn: sqlite3.Connection, kind: str) -> bool:
    try:
        return conn.execute("SELECT 1 FROM run_notices WHERE kind=?", (kind,)).fetchone() is not None
    except sqlite3.OperationalError:
        return False


def rotate_own_log(data_dir, name: str) -> None:
    """Size-cap this agent's log (copy and truncate; launchd keeps its descriptor). Creates
    nothing and never raises."""
    from nicu.service.logs import rotate_log

    try:
        rotate_log(Path(data_dir) / "logs" / f"{name}.log")
    except OSError:
        pass


def _utc(dt: datetime) -> datetime:
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)


def last_good_sync(conn: sqlite3.Connection) -> datetime | None:
    """Finish time of the newest *pipeline* run with status ok or partial (aware, UTC).

    A manual sync only pulls raw data, so it never makes the dashboard fresh."""
    best = None
    for r in conn.execute(
        "SELECT finished_at FROM sync_runs WHERE status IN ('ok','partial') "
        "AND trigger='pipeline' AND finished_at IS NOT NULL"
    ):
        try:
            at = _utc(datetime.fromisoformat(r[0]))
        except ValueError:
            continue
        if best is None or at > best:
            best = at
    return best


def needs_login(conn: sqlite3.Connection, patient_key: str) -> bool:
    """True when the patient's newest sync result is auth_expired."""
    row = conn.execute(
        "SELECT status FROM sync_patient_results WHERE patient_key=? "
        "ORDER BY run_id DESC, rowid DESC LIMIT 1",
        (patient_key,),
    ).fetchone()
    return row is not None and row[0] == "auth_expired"


def pipeline_is_fresh(conn: sqlite3.Connection, now: datetime, minutes: int) -> bool:
    last = last_good_sync(conn)
    if last is None:
        return False
    return (_utc(now) - last).total_seconds() < minutes * 60


def notes_waiting(conn: sqlite3.Connection, cfg) -> bool:
    """True when a patient who can sync has notes Claude has not read yet. The sync right after a
    sign-in makes the data fresh without reading notes, and a capped run leaves some behind."""
    return any(
        not needs_login(conn, p.key) and pending_notes(conn, p.key, cfg.ai.model) for p in cfg.patients
    )


def summary_due(conn: sqlite3.Connection, cfg, key: str, now: datetime) -> tuple[bool, str]:
    """(due, reason). Not due before 07:30 local, when today has a summary, or when no
    note is newer than the last one. It does not look at hourly_summary_until."""
    now = _utc(now)
    if now.astimezone(ZoneInfo(cfg.timezone)).time() < SUMMARY_START:
        return False, TOO_EARLY
    inputs = build_inputs(conn, key, cfg.timezone, now, cfg.summary.recent_days)
    why = skip_reason(conn, cfg, key, now, inputs)
    if why is None:
        return True, DUE
    return False, EXISTS if why == "skipped_exists" else NO_NEW_NOTES


def last_summary_slot(until: str) -> time:
    """Local time of the last summary slot for `hourly_summary_until` (7:30 at the earliest)."""
    uh, um = (int(x) for x in until.split(":"))
    h = uh if um >= 30 else uh - 1
    return max(time(h, 30), SUMMARY_START) if h >= 7 else SUMMARY_START


def summary_should_wait(conn: sqlite3.Connection, cfg, now: datetime) -> bool:
    """True when a due summary should wait for the pipeline: the data is not fresh, someone can
    still be updated (not every patient needs a sign-in), it is before 10:30 local, and a later
    summary slot exists today (so waiting never costs the day's summary)."""
    now = _utc(now)
    local = now.astimezone(ZoneInfo(cfg.timezone)).time()
    until = getattr(getattr(cfg, "service", None), "hourly_summary_until", "22:30")
    if local >= SUMMARY_WAIT_UNTIL or local >= last_summary_slot(until):
        return False
    if pipeline_is_fresh(conn, now, PIPELINE_STALE_MINUTES):
        return False
    return not (cfg.patients and all(needs_login(conn, p.key) for p in cfg.patients))
