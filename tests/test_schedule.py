"""Freshness, login and summary-due guards. Fake clock, in-memory database."""

import sqlite3
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from nicu import schedule
from nicu.store import db
from nicu.store.runs import PatientResult, finish_run, record_patient_result, start_run
from nicu.summary import store
from nicu.summary.store import SummaryRow

PT = ZoneInfo("America/Los_Angeles")
CFG = SimpleNamespace(timezone="America/Los_Angeles",
                      summary=SimpleNamespace(recent_days=7, model="m"))


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript(db.SCHEMA)
    db._migrate(c)
    return c


def _run(conn, at, *statuses, keys=("a", "b"), trigger="pipeline"):
    run_id = start_run(conn, trigger, at)
    for key, st in zip(keys, statuses, strict=False):
        record_patient_result(conn, run_id, key, PatientResult(status=st))
    finish_run(conn, run_id, at)
    return run_id


NOW = datetime(2026, 12, 18, 20, 0, tzinfo=UTC)


def test_last_good_sync_none_then_ok_and_partial_count_failed_does_not(conn):
    assert schedule.last_good_sync(conn) is None
    _run(conn, NOW - timedelta(minutes=10), "error", "auth_expired")  # failed
    assert schedule.last_good_sync(conn) is None
    _run(conn, NOW - timedelta(minutes=100), "ok", "error")  # partial
    assert schedule.last_good_sync(conn) == NOW - timedelta(minutes=100)
    assert schedule.pipeline_is_fresh(conn, NOW, 110)
    assert not schedule.pipeline_is_fresh(conn, NOW, 90)


def test_fresh_boundary_and_naive_timestamps(conn):
    _run(conn, (NOW - timedelta(minutes=120)).replace(tzinfo=None), "ok", "ok")
    assert not schedule.pipeline_is_fresh(conn, NOW, 120)
    assert schedule.pipeline_is_fresh(conn, NOW, 121)


def test_needs_login_follows_the_latest_result_only(conn):
    assert not schedule.needs_login(conn, "a")
    _run(conn, NOW - timedelta(hours=3), "ok", "ok")
    _run(conn, NOW - timedelta(hours=2), "auth_expired", "ok")
    assert schedule.needs_login(conn, "a") and not schedule.needs_login(conn, "b")
    _run(conn, NOW - timedelta(hours=1), "ok", "ok")
    assert not schedule.needs_login(conn, "a")


def _note(conn, key, at):
    conn.execute(
        "INSERT INTO notes (patient_key, doc_id, doc_version, written_at, type_label,"
        " api_role_code, api_role_label, status, text, text_hash)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)",
        (key, f"d{at.isoformat()}", "1", at.isoformat(), "Progress Notes", "2080N0001X",
         "Physician", "ok", "text", "h"))
    conn.commit()


def _summary(conn, key, day, through, status="ok"):
    store.save(conn, SummaryRow(
        patient_key=key, local_date=day, model="m", prompt_version="p", status=status,
        summary_json='{"progress":[],"concerns":[],"goals":[],"questions_for_team":[]}'
        if status == "ok" else None,
        through_note_at=through, input_tokens=1, output_tokens=1, usd=0.0,
        created_at=NOW.isoformat(), attempts=1))


def _pt(h, m, day=(2026, 12, 18)):
    return datetime(*day, h, m, tzinfo=PT)


def test_due_gate_at_0730_pt(conn):
    _note(conn, "a", _pt(6, 0))
    assert schedule.summary_due(conn, CFG, "a", _pt(7, 29)) == (False, "too_early")
    assert schedule.summary_due(conn, CFG, "a", _pt(7, 30)) == (True, "due")


def test_not_due_when_today_exists_or_no_new_notes(conn):
    _note(conn, "a", _pt(6, 0))
    _summary(conn, "a", "2026-12-18", _pt(6, 0).isoformat())
    assert schedule.summary_due(conn, CFG, "a", _pt(9, 0)) == (False, "exists")
    # next day: no summary today but no note newer than the last summary
    assert schedule.summary_due(conn, CFG, "a", _pt(9, 0, (2026, 12, 19))) == (
        False, "no_new_notes")
    _note(conn, "a", _pt(20, 0))
    assert schedule.summary_due(conn, CFG, "a", _pt(9, 0, (2026, 12, 19))) == (True, "due")


def test_no_notes_is_not_due(conn):
    assert schedule.summary_due(conn, CFG, "a", _pt(9, 0)) == (False, "no_new_notes")


def test_utc_now_and_dst_dates(conn):
    _note(conn, "a", datetime(2026, 3, 1, tzinfo=UTC))
    # PST day (UTC-8): 15:29 UTC is 07:29, 15:30 UTC is 07:30
    assert schedule.summary_due(conn, CFG, "a", datetime(2026, 3, 7, 15, 29, tzinfo=UTC))[1] == "too_early"
    assert schedule.summary_due(conn, CFG, "a", datetime(2026, 3, 7, 15, 30, tzinfo=UTC)) == (True, "due")
    # PDT day (UTC-7), the day after the change: 14:29 UTC is 07:29
    assert schedule.summary_due(conn, CFG, "a", datetime(2026, 3, 9, 14, 29, tzinfo=UTC))[1] == "too_early"
    assert schedule.summary_due(conn, CFG, "a", datetime(2026, 3, 9, 14, 30, tzinfo=UTC)) == (True, "due")
    # the change day itself (March 8, 2026): 14:30 UTC is 07:30 PDT
    assert schedule.summary_due(conn, CFG, "a", datetime(2026, 3, 8, 14, 30, tzinfo=UTC)) == (True, "due")
    assert schedule.summary_due(conn, CFG, "a", datetime(2026, 3, 8, 14, 29, tzinfo=UTC))[1] == "too_early"


def test_reasons_are_a_fixed_set():
    assert set(schedule.REASONS) == {"due", "too_early", "exists", "no_new_notes"}


def test_manual_and_other_syncs_never_make_the_pipeline_fresh(conn):
    _run(conn, NOW - timedelta(minutes=5), "ok", "ok", trigger="manual")
    assert schedule.last_good_sync(conn) is None
    assert not schedule.pipeline_is_fresh(conn, NOW, 110)
    _run(conn, NOW - timedelta(minutes=50), "ok", "ok", trigger="pipeline")
    assert schedule.last_good_sync(conn) == NOW - timedelta(minutes=50)


def _wait_cfg(until="22:30", keys=("a", "b")):
    return SimpleNamespace(
        timezone="America/Los_Angeles",
        service=SimpleNamespace(hourly_summary_until=until),
        patients=tuple(SimpleNamespace(key=k) for k in keys),
    )


def _at(h, m=0):
    return datetime(2026, 12, 18, h, m, tzinfo=PT).astimezone(UTC)


def test_summary_waits_only_when_someone_can_still_be_updated(conn):
    cfg = _wait_cfg()
    assert schedule.summary_should_wait(conn, cfg, _at(8, 30))
    _run(conn, _at(5, 0), "auth_expired", "ok")  # one twin needs login: the other still updates
    assert schedule.summary_should_wait(conn, cfg, _at(8, 30))
    _run(conn, _at(5, 5), "auth_expired", "auth_expired")  # everyone: nothing will refresh
    assert not schedule.summary_should_wait(conn, cfg, _at(8, 30))


def test_summary_never_waits_past_the_last_configured_slot(conn):
    cfg = _wait_cfg(until="09:30")  # slots 07:30, 08:30, 09:30
    assert schedule.summary_should_wait(conn, cfg, _at(8, 30))
    assert not schedule.summary_should_wait(conn, cfg, _at(9, 30))  # the last slot summarizes
    assert not schedule.summary_should_wait(conn, _wait_cfg(until="07:30"), _at(7, 30))
    assert schedule.last_summary_slot("10:15").hour == 9
    assert schedule.last_summary_slot("22:30").hour == 22
    assert schedule.last_summary_slot("22:00").hour == 21


def test_notices_set_and_clear(conn):
    assert not schedule.has_notice(conn, schedule.NOTICE_NO_KEY)
    schedule.set_notice(conn, schedule.NOTICE_NO_KEY, True, NOW)
    schedule.set_notice(conn, schedule.NOTICE_NO_KEY, True, NOW)
    assert schedule.has_notice(conn, schedule.NOTICE_NO_KEY)
    schedule.set_notice(conn, schedule.NOTICE_NO_KEY, False, NOW)
    assert not schedule.has_notice(conn, schedule.NOTICE_NO_KEY)
