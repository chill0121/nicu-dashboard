"""facts-v4 in the derived layer: standing phrases, topic follow-ups, path home. Invented data."""

from datetime import UTC, date, datetime, timedelta

import pytest

from nicu.derive import followups
from nicu.derive.brady import (
    FLAG_COUNT,
    FLAG_NONE,
    FLAG_NONE_PARTIAL,
    FLAG_NOT_STATED,
    FLAG_SOME,
    tracker,
)
from nicu.derive.followups import compute, mark_reviewed, visible
from nicu.derive.pathhome import path_home
from nicu.store.db import connect

from .test_brady import LA, NOW, TODAY, brady, note, some, status

AT = "2026-06-10T14:00:00Z"
EARLIER = "2026-06-08T14:00:00Z"


@pytest.fixture
def conn(tmp_path):
    return connect(tmp_path / "data")


def set_kind(conn, doc, kind):
    with conn:
        conn.execute("UPDATE brady_events SET kind=? WHERE doc_id=?", (kind, doc))


def flag(conn, day=TODAY):
    return tracker(conn, "a", LA, NOW).day_flags_7d[day]


# --- bradycardia kind ----------------------------------------------------------------
def test_standing_phrase_is_not_an_event_and_does_not_move_the_last_event(conn):
    note(conn, "d0", EARLIER)
    brady(conn, "d0", EARLIER, 2)
    note(conn, "d1", AT, "physician_neonatology")
    some(conn, "d1", AT)
    assert flag(conn) == FLAG_SOME
    set_kind(conn, "d1", "standing")
    t = tracker(conn, "a", LA, NOW)
    assert t.day_flags_7d[TODAY] not in (FLAG_SOME, FLAG_COUNT)
    assert t.last_event_date == date(2026, 6, 8) and t.since_last_text == "last recorded 2 days ago"


def test_standing_phrase_softens_none_reported(conn):
    note(conn, "d1", AT)
    status(conn, "d1", AT)
    assert flag(conn) == FLAG_NONE
    note(conn, "d2", AT, "physician_neonatology")
    some(conn, "d2", AT)
    set_kind(conn, "d2", "standing")
    assert flag(conn) == FLAG_NONE_PARTIAL


@pytest.mark.parametrize("kw", [{"time_text": "02:15"}, {"date_text": "6/10"}])
def test_a_time_or_date_beats_the_standing_label(conn, kw):
    note(conn, "d1", AT)
    some(conn, "d1", AT, **kw)
    set_kind(conn, "d1", "standing")
    assert flag(conn) == FLAG_SOME


def test_a_count_beats_the_standing_label(conn):
    note(conn, "d1", AT)
    brady(conn, "d1", AT, 2)
    set_kind(conn, "d1", "standing")
    assert flag(conn) == FLAG_COUNT


def test_past_event_without_a_date_is_not_put_on_the_note_day(conn):
    note(conn, "d1", AT)
    some(conn, "d1", AT)
    set_kind(conn, "d1", "past")
    t = tracker(conn, "a", LA, NOW)
    assert t.day_flags_7d[TODAY] == FLAG_NOT_STATED and t.last_event_date is None
    assert t.undatable_rows == 1


def test_past_event_with_a_time_or_short_period_still_counts(conn):
    note(conn, "d1", AT)
    brady(conn, "d1", AT, 1, period_text="overnight")
    set_kind(conn, "d1", "past")
    assert flag(conn) == FLAG_COUNT


# --- follow-ups by topic -------------------------------------------------------------
def event(conn, doc, at, quote, topic, due=None, cat="test_planned"):
    with conn:
        conn.execute(
            "INSERT INTO note_events (patient_key, doc_id, at, category, needs_followup, quote,"
            " due_text, topic) VALUES ('a',?,?,?,1,?,?,?)", (doc, at, cat, quote, due, topic))


def shown(conn, now=NOW):
    return visible(compute(conn, "a", LA, now), now)


def test_rephrased_mentions_of_one_test_are_one_item(conn):
    event(conn, "d1", EARLIER, "Repeat head ultrasound at term", "head_ultrasound", "at term")
    event(conn, "d2", AT, "Will need HUS near term", "head_ultrasound", None, "imaging_result")
    (item,) = shown(conn)
    assert item.label == "Head ultrasound" and item.quote == "Will need HUS near term"
    mark_reviewed(conn, item.dedupe_key, "a", "p", NOW)
    event(conn, "d3", AT, "HUS before discharge", "head_ultrasound")
    assert [i.reviewed for i in shown(conn)] == [True]


def test_undated_mention_joins_the_dated_one_and_new_date_is_a_new_item(conn):
    event(conn, "d1", EARLIER, "Eye exam booked 6/20", "eye_exam", "6/20")
    event(conn, "d2", AT, "Eye exam pending", "eye_exam")
    (item,) = shown(conn)
    assert item.due.day == date(2026, 6, 20)
    mark_reviewed(conn, item.dedupe_key, "a", "p", NOW)
    event(conn, "d3", AT, "Eye exam moved to 6/24", "eye_exam", "6/24")
    got = {i.due.day: i.reviewed for i in shown(conn)}
    assert got[date(2026, 6, 24)] is False


def test_general_topics_are_not_merged_without_a_shared_date(conn):
    event(conn, "d1", AT, "Cardiology consult requested", "consult")
    event(conn, "d1", AT, "Genetics consult requested", "consult")
    assert len(shown(conn)) == 2


def test_two_general_appointments_on_one_day_stay_separate(conn):
    event(conn, "d1", AT, "Cardiology consult 6/20", "consult", "6/20")
    event(conn, "d1", AT, "Genetics consult 6/20", "consult", "6/20")
    assert len(shown(conn)) == 2


def test_review_made_on_the_old_wording_carries_over(conn):
    old = f"note:a:test_planned:{followups.quote_key('Eye exam booked 6/20')}"
    mark_reviewed(conn, old, "a", "p", NOW)
    event(conn, "d1", AT, "Eye exam booked 6/20", "eye_exam", "6/20", "procedure")
    (item,) = shown(conn)
    assert item.reviewed


def test_a_date_in_the_quote_that_is_not_due_is_ignored_for_v4_rows(conn):
    event(conn, "d1", AT, "Newborn screen sent 6/10, pending", "newborn_screen", None)
    (item,) = shown(conn)
    assert item.due is None


def test_rows_without_a_topic_keep_the_old_rules(conn):
    event(conn, "d1", AT, "Eye exam booked 6/20", None)
    (item,) = shown(conn)
    assert item.due.day == date(2026, 6, 20) and item.label == "Test planned"


# --- path home -----------------------------------------------------------------------
def care(conn, doc, at, kind, value, date_text=None):
    with conn:
        conn.execute("INSERT INTO care_status (patient_key, doc_id, at, kind, value, date_text, quote)"
                     " VALUES ('a',?,?,?,?,?,'q')", (doc, at, kind, value, date_text))


def oral(conn, doc, at, volume, percent, period="24h"):
    with conn:
        conn.execute("INSERT INTO oral_totals (patient_key, doc_id, at, volume_ml, percent, period,"
                     " quote) VALUES ('a',?,?,?,?,?,'q')", (doc, at, volume, percent, period))


def test_path_home_uses_the_newest_statement_of_each(conn):
    care(conn, "d0", EARLIER, "crib", "isolette")
    care(conn, "d1", AT, "crib", "open_crib")
    care(conn, "d1", AT, "caffeine", "stopped", "6/7")
    care(conn, "d9", "2026-07-01T00:00:00Z", "crib", "isolette")  # after now
    p = path_home(conn, "a", LA, NOW)
    assert (p.crib.value, p.crib.doc_id) == ("open_crib", "d1")
    assert (p.caffeine.value, p.caffeine.day) == ("stopped", date(2026, 6, 7))


def test_oral_total_prefers_a_day_over_a_shift_and_keeps_a_daily_percent_trend(conn):
    oral(conn, "d0", EARLIER, 60, 20)
    oral(conn, "d1", "2026-06-09T14:00:00Z", 90, 31)
    oral(conn, "d2", AT, None, 60, "shift")
    p = path_home(conn, "a", LA, NOW)
    assert (p.oral.volume_ml, p.oral.percent) == (90, 31)
    assert p.oral_percents == [20, 31]
    oral(conn, "d3", (NOW - timedelta(days=9)).isoformat(), 10, 5)
    assert path_home(conn, "a", LA, NOW).oral_percents == [20, 31]  # last 7 days


def test_nothing_stated_gives_an_empty_path_home(conn):
    p = path_home(conn, "a", LA, datetime(2026, 6, 10, tzinfo=UTC))
    assert p.oral is None and p.crib is None and p.caffeine is None and p.oral_percents == []


# --- found on real wording: shift notes that say "occasional events" ---------------------
def standing(conn, doc, at, role="physician_neonatology"):
    note(conn, doc, at, role)
    some(conn, doc, at)
    set_kind(conn, doc, "standing")


def test_standing_day_says_so_and_flags_the_last_event_as_uncertain(conn):
    note(conn, "d0", EARLIER)
    brady(conn, "d0", EARLIER, 1)
    assert tracker(conn, "a", LA, NOW).standing_since_last is False
    standing(conn, "d1", AT)
    t = tracker(conn, "a", LA, NOW)
    assert t.day_flags_7d[TODAY] == "standing" and t.today_count is None
    assert t.today_text == "occasional events mentioned"
    assert t.last_event_date == date(2026, 6, 8) and t.standing_since_last is True


def test_standing_phrase_before_or_on_the_last_event_day_adds_no_doubt(conn):
    standing(conn, "d0", EARLIER)
    note(conn, "d1", AT)
    brady(conn, "d1", AT, 1)
    assert tracker(conn, "a", LA, NOW).standing_since_last is False


def test_week_of_wins_over_the_single_day_so_the_item_lasts_the_week(conn):
    event(conn, "d1", EARLIER, "Eye check planned for week of 6/15", "eye_exam", "week of 6/15")
    event(conn, "d2", AT, "Eye exam on 6/15", "eye_exam", "6/15")
    (item,) = shown(conn)
    assert item.due.day == date(2026, 6, 15) and item.due.last_day > item.due.day


def test_nurse_shift_note_with_occasional_events_counts_as_events_that_day(conn):
    standing(conn, "d1", AT, role="nurse")
    t = tracker(conn, "a", LA, NOW)
    assert t.day_flags_7d[TODAY] == FLAG_SOME and t.today_count is None
    assert t.last_event_date == TODAY and t.standing_since_last is False


@pytest.mark.parametrize("role", ["physician_other", "speech_therapy", "music_therapy", None])
def test_the_same_remark_from_anyone_else_is_general(conn, role):
    standing(conn, "d1", AT, role=role)
    assert flag(conn) == "standing"


def test_copied_background_in_a_therapist_note_does_not_undo_the_doctor(conn):
    note(conn, "md", EARLIER, "physician_neonatology")
    note(conn, "slp", AT, "speech_therapy")
    care(conn, "slp", AT, "caffeine", "on")
    assert path_home(conn, "a", LA, NOW).caffeine.value == "on"  # nothing better is known
    care(conn, "md", EARLIER, "caffeine", "stopped")
    care(conn, "md", EARLIER, "crib", "open_crib")
    care(conn, "slp", AT, "crib", "isolette")
    p = path_home(conn, "a", LA, NOW)
    assert (p.caffeine.value, p.crib.value) == ("stopped", "open_crib")


def test_a_recent_percent_is_kept_when_a_newer_note_gives_only_ml(conn):
    oral(conn, "d1", "2026-06-10T08:00:00Z", None, 31)
    oral(conn, "d2", AT, 90, None)
    assert path_home(conn, "a", LA, NOW).oral.percent == 31
    oral(conn, "d3", "2026-06-10T15:00:00Z", 95, 33)
    assert path_home(conn, "a", LA, NOW).oral.volume_ml == 95


def test_an_old_percent_gives_way_to_a_new_volume(conn):
    oral(conn, "d1", EARLIER, None, 31)
    oral(conn, "d2", AT, 90, None)
    p = path_home(conn, "a", LA, NOW)
    assert (p.oral.volume_ml, p.oral.percent) == (90, None)
