from datetime import UTC, date, datetime, timedelta

import pytest

from nicu.derive.brady import event_time, parse_clock, since_text, tracker
from nicu.store.db import connect

LA = "America/Los_Angeles"
# 2026-06-10 09:15 PDT (UTC-7)
NOW = datetime(2026, 6, 10, 16, 15, tzinfo=UTC)
TODAY = date(2026, 6, 10)


@pytest.fixture
def conn(tmp_path):
    return connect(tmp_path / "data")


def note(conn, doc, at, role="nurse", key="a"):
    with conn:
        conn.execute(
            "INSERT INTO visits (patient_key, doc_id, at, role) VALUES (?,?,?,?)",
            (key, doc, at, role),
        )


def brady(conn, doc, at, count, time_text=None, period_text=None, key="a"):
    with conn:
        conn.execute(
            "INSERT INTO brady_events (patient_key, doc_id, at, count, time_text, stimulation,"
            " period_text, quote) VALUES (?,?,?,?,?,'none',?,'q')",
            (key, doc, at, count, time_text, period_text),
        )


def strip_counts(t):
    return [c for _, c in t.strip_7d]


# --- parse_clock -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("02:15", (2, 15)),
        ("14:15", (14, 15)),
        ("00:05", (0, 5)),
        ("23:59", (23, 59)),
        ("0215", (2, 15)),
        ("0215 hrs", (2, 15)),
        ("2315 hrs", (23, 15)),
        ("1230 hrs", (12, 30)),
        ("2015h", (20, 15)),
        ("0930", (9, 30)),
        ("09:30", (9, 30)),
        ("at 02:15", (2, 15)),
        ("@ 0215", (2, 15)),
        ("  02:15  ", (2, 15)),
        ("2:15 AM", (2, 15)),
        ("2:15 pm", (14, 15)),
        ("2:15PM", (14, 15)),
        ("2:15 p.m.", (14, 15)),
        ("2 am", (2, 0)),
        ("12:30 AM", (0, 30)),
        ("12:15 AM", (0, 15)),
        ("12:15 PM", (12, 15)),
        ("10:30 pm", (22, 30)),
        ("12 PM", (12, 0)),
        ("13:05", (13, 5)),
    ],
)
def test_parse_clock_accepts_unambiguous_times(text, expected):
    assert parse_clock(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        None,
        "",
        "overnight",
        "this morning",
        "during the night",
        "early AM",
        "around 2 am",
        "approx 02:15",
        "2:15",  # no AM/PM and single-digit hour: 02:15 or 14:15?
        "9:30",
        "10:30",  # 10-12 without AM/PM: 24-hour or 12-hour?
        "11:45",
        "12:15",
        "2315",  # HHMM without leading 0 or suffix
        "2015",  # year-like
        "1230",
        "\uff10\uff12:\uff11\uff15",  # fullwidth digits
        "\u0660\u0662:\u0661\u0665",  # Arabic-Indic digits
        "\uff10\uff12\uff11\uff15",
        "02:00-04:00",
        "0200 to 0400",
        "between 02:00 and 04:00",
        "02:15 and 04:30",
        "02:15, 04:30",
        "0215 yesterday",
        "24:00",
        "25:10",
        "02:60",
        "0275",
        "13:15 PM",
        "0 am",
        "215",
        "02152",
        "with feeds",
    ],
)
def test_parse_clock_rejects_vague_or_ambiguous(text):
    assert parse_clock(text) is None


# --- since_text ------------------------------------------------------------------


def test_since_text():
    assert since_text(timedelta(minutes=0)) == "0 min"
    assert since_text(timedelta(minutes=59)) == "59 min"
    assert since_text(timedelta(hours=7, minutes=59)) == "7 h"
    assert since_text(timedelta(hours=47)) == "47 h"
    assert since_text(timedelta(hours=50)) == "2 d"


# --- tracker: counts -------------------------------------------------------------


def test_no_notes_at_all(conn):
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count is None
    assert t.last_24h_count is None
    assert t.last_event_at is None and t.since_last_text is None
    assert t.time_stated is False
    assert t.latest_note_at is None
    assert t.strip_7d == [(TODAY - timedelta(days=6 - i), None) for i in range(7)]


def test_two_notes_same_day_take_max_not_sum(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    note(conn, "d2", "2026-06-10T15:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 2)
    brady(conn, "d2", "2026-06-10T15:00:00Z", 3)
    assert tracker(conn, "a", LA, NOW).today_count == 3


def test_same_events_twice_in_one_note_take_max_not_sum(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 2, time_text="02:15")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 2)
    assert tracker(conn, "a", LA, NOW).today_count == 2
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1)
    assert tracker(conn, "a", LA, NOW).today_count == 2


def test_note_without_brady_rows_is_zero(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count == 0
    assert strip_counts(t) == [None] * 6 + [0]


def test_strip_distinguishes_zero_from_no_notes(conn):
    note(conn, "d1", "2026-06-04T18:00:00Z")  # 6 days ago, oldest strip day
    brady(conn, "d1", "2026-06-04T18:00:00Z", 4)
    note(conn, "d2", "2026-06-07T18:00:00Z")  # noted, no events
    note(conn, "d3", "2026-06-09T18:00:00Z")
    brady(conn, "d3", "2026-06-09T18:00:00Z", 1)
    note(conn, "d0", "2026-06-03T18:00:00Z")  # before the strip
    brady(conn, "d0", "2026-06-03T18:00:00Z", 9)
    t = tracker(conn, "a", LA, NOW)
    assert [d for d, _ in t.strip_7d] == [date(2026, 6, 4) + timedelta(days=i) for i in range(7)]
    assert strip_counts(t) == [4, None, None, 0, None, 1, None]
    assert t.today_count is None


def test_day_with_notes_decided_from_visits_not_notes_table(conn):
    # A notes row with no extraction yields no visits row: the day stays "not stated".
    with conn:
        conn.execute(
            "INSERT INTO notes (patient_key, doc_id, written_at, status) VALUES ('a','n1',?,'ok')",
            ("2026-06-10T14:00:00Z",),
        )
    assert tracker(conn, "a", LA, NOW).today_count is None


def test_brady_rows_without_a_visit_row_are_ignored(conn):
    brady(conn, "orphan", "2026-06-10T14:00:00Z", 5)
    assert tracker(conn, "a", LA, NOW).today_count is None


def test_null_count_rows_ignored(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", None)
    assert tracker(conn, "a", LA, NOW).today_count == 0


def test_patient_scoped(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z", key="b")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 3, time_text="02:15", key="b")
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count is None and t.last_event_at is None


def test_notes_after_now_and_without_time_ignored(conn):
    note(conn, "d1", "2026-06-10T17:00:00Z")  # after NOW
    brady(conn, "d1", "2026-06-10T17:00:00Z", 3, time_text="02:15")
    note(conn, "d2", None)
    brady(conn, "d2", None, 4)
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count is None
    assert t.last_event_at is None and t.time_stated is False
    assert t.latest_note_at is None


def test_latest_note_at(conn):
    note(conn, "d1", "2026-06-09T14:00:00Z")
    note(conn, "d2", "2026-06-10T14:00:00Z")
    note(conn, "d3", "2026-06-08T14:00:00Z")
    assert tracker(conn, "a", LA, NOW).latest_note_at == "2026-06-10T14:00:00Z"


def test_last_24h_is_max_per_note_in_window(conn):
    note(conn, "d1", "2026-06-09T15:15:00Z")  # 25 h before NOW
    brady(conn, "d1", "2026-06-09T15:15:00Z", 9)
    note(conn, "d2", "2026-06-09T17:15:00Z")  # 23 h before
    brady(conn, "d2", "2026-06-09T17:15:00Z", 2)
    note(conn, "d3", "2026-06-10T15:15:00Z")
    brady(conn, "d3", "2026-06-10T15:15:00Z", 4)
    assert tracker(conn, "a", LA, NOW).last_24h_count == 4


def test_last_24h_none_without_notes_in_window(conn):
    note(conn, "d1", "2026-06-09T15:00:00Z")
    brady(conn, "d1", "2026-06-09T15:00:00Z", 2)
    assert tracker(conn, "a", LA, NOW).last_24h_count is None


def test_last_24h_zero_with_note_but_no_events(conn):
    note(conn, "d1", "2026-06-10T15:00:00Z")
    assert tracker(conn, "a", LA, NOW).last_24h_count == 0


# --- tracker: last event time ----------------------------------------------------


def test_count_without_time_is_not_stated(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 2, period_text="overnight")
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count == 2
    assert t.time_stated is False
    assert t.last_event_at is None and t.since_last_text is None


def test_vague_time_text_is_not_stated(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 2, time_text="overnight")
    t = tracker(conn, "a", LA, NOW)
    assert t.time_stated is False and t.last_event_at is None


def test_stated_time_on_note_date(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")  # 07:00 PDT
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="02:15")
    t = tracker(conn, "a", LA, NOW)
    assert t.last_event_at == datetime(2026, 6, 10, 9, 15, tzinfo=UTC)  # 02:15 PDT
    assert t.time_stated is True
    assert t.since_last_text == "7 h"


def test_latest_of_several_stated_times(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="0130")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="4:40 AM")
    t = tracker(conn, "a", LA, NOW)
    assert t.last_event_at == datetime(2026, 6, 10, 11, 40, tzinfo=UTC)


def test_time_after_note_uses_previous_day(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")  # 07:00 PDT
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="23:10")
    t = tracker(conn, "a", LA, NOW)
    assert t.last_event_at == datetime(2026, 6, 10, 6, 10, tzinfo=UTC)  # 06-09 23:10 PDT


def test_time_shortly_after_note_is_ambiguous(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")  # 07:00 PDT
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="08:30")
    t = tracker(conn, "a", LA, NOW)
    assert t.last_event_at is None and t.time_stated is False


def test_event_later_than_now_ignored(conn):
    # Written 08:00 PDT on 06-10, NOW is 09:15 PDT: "09:50" is after both the note and NOW.
    note(conn, "d1", "2026-06-10T15:00:00Z")
    brady(conn, "d1", "2026-06-10T15:00:00Z", 1, time_text="09:50")
    t = tracker(conn, "a", LA, NOW)
    assert t.last_event_at is None and t.since_last_text is None


def test_untimed_events_in_later_note_hide_older_time(conn):
    note(conn, "d1", "2026-06-09T14:00:00Z")
    brady(conn, "d1", "2026-06-09T14:00:00Z", 1, time_text="02:15")
    note(conn, "d2", "2026-06-10T14:00:00Z")
    brady(conn, "d2", "2026-06-10T14:00:00Z", 2)  # events, no time: could be later
    t = tracker(conn, "a", LA, NOW)
    assert t.last_event_at is None and t.time_stated is False


def test_later_note_with_zero_events_keeps_older_time(conn):
    note(conn, "d1", "2026-06-09T14:00:00Z")
    brady(conn, "d1", "2026-06-09T14:00:00Z", 1, time_text="02:15")
    note(conn, "d2", "2026-06-10T14:00:00Z")
    brady(conn, "d2", "2026-06-10T14:00:00Z", 0)
    t = tracker(conn, "a", LA, NOW)
    assert t.last_event_at == datetime(2026, 6, 9, 9, 15, tzinfo=UTC)
    assert t.since_last_text == "31 h"


def test_untimed_row_with_more_events_than_timed_rows_hides_time(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="02:15")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 3)
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count == 3
    assert t.last_event_at is None


def test_untimed_events_in_older_note_do_not_hide_newer_time(conn):
    note(conn, "d1", "2026-06-09T14:00:00Z")
    brady(conn, "d1", "2026-06-09T14:00:00Z", 2)
    note(conn, "d2", "2026-06-10T14:00:00Z")
    brady(conn, "d2", "2026-06-10T14:00:00Z", 1, time_text="02:15")
    t = tracker(conn, "a", LA, NOW)
    assert t.last_event_at == datetime(2026, 6, 10, 9, 15, tzinfo=UTC)


# --- DST -------------------------------------------------------------------------


def test_day_boundaries_across_spring_forward(conn):
    now = datetime(2026, 3, 9, 18, 0, tzinfo=UTC)  # 2026-03-09 11:00 PDT
    note(conn, "d1", "2026-03-08T07:30:00Z")  # 03-07 23:30 PST
    brady(conn, "d1", "2026-03-08T07:30:00Z", 5)
    note(conn, "d2", "2026-03-08T08:30:00Z")  # 03-08 00:30 PST
    brady(conn, "d2", "2026-03-08T08:30:00Z", 1)
    note(conn, "d3", "2026-03-09T06:30:00Z")  # 03-08 23:30 PDT (23-hour day)
    brady(conn, "d3", "2026-03-09T06:30:00Z", 2)
    t = tracker(conn, "a", LA, now)
    assert t.strip_7d[-3:] == [(date(2026, 3, 7), 5), (date(2026, 3, 8), 2), (date(2026, 3, 9), None)]


def test_day_boundaries_across_fall_back(conn):
    now = datetime(2026, 11, 2, 18, 0, tzinfo=UTC)  # 2026-11-02 10:00 PST
    note(conn, "d1", "2026-11-01T06:30:00Z")  # 10-31 23:30 PDT
    brady(conn, "d1", "2026-11-01T06:30:00Z", 5)
    note(conn, "d2", "2026-11-02T07:30:00Z")  # 11-01 23:30 PST (25-hour day)
    brady(conn, "d2", "2026-11-02T07:30:00Z", 1)
    t = tracker(conn, "a", LA, now)
    assert t.strip_7d[-3:] == [(date(2026, 10, 31), 5), (date(2026, 11, 1), 1), (date(2026, 11, 2), None)]


def test_time_in_spring_forward_gap_is_not_stated(conn):
    now = datetime(2026, 3, 8, 18, 0, tzinfo=UTC)
    note(conn, "d1", "2026-03-08T15:00:00Z")  # 08:00 PDT
    brady(conn, "d1", "2026-03-08T15:00:00Z", 1, time_text="02:30")  # does not exist
    assert tracker(conn, "a", LA, now).last_event_at is None


def test_valid_time_on_spring_forward_day(conn):
    now = datetime(2026, 3, 8, 18, 0, tzinfo=UTC)
    note(conn, "d1", "2026-03-08T15:00:00Z")  # 08:00 PDT
    brady(conn, "d1", "2026-03-08T15:00:00Z", 1, time_text="03:00")
    assert tracker(conn, "a", LA, now).last_event_at == datetime(2026, 3, 8, 10, 0, tzinfo=UTC)


def test_repeated_hour_on_fall_back_is_not_stated(conn):
    now = datetime(2026, 11, 1, 18, 0, tzinfo=UTC)
    note(conn, "d1", "2026-11-01T16:00:00Z")  # 08:00 PST
    brady(conn, "d1", "2026-11-01T16:00:00Z", 1, time_text="01:30")  # happens twice
    assert tracker(conn, "a", LA, now).last_event_at is None


def test_previous_day_fallback_crossing_dst(conn):
    # Written 03-08 08:00 PDT; "23:10" is after it, so 03-07 23:10 PST = 03-08 07:10Z.
    now = datetime(2026, 3, 8, 18, 0, tzinfo=UTC)
    note(conn, "d1", "2026-03-08T15:00:00Z")
    brady(conn, "d1", "2026-03-08T15:00:00Z", 1, time_text="23:10")
    assert tracker(conn, "a", LA, now).last_event_at == datetime(2026, 3, 8, 7, 10, tzinfo=UTC)


# --- fix round: C1 (stated but unusable time) ------------------------------------


def test_stated_but_unparseable_time_hides_earlier_time(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")  # 07:00 PDT
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="02:15")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="around 06:00")
    t = tracker(conn, "a", LA, NOW)
    assert t.last_event_at is None and t.time_stated is False and t.since_last_text is None


def test_stated_time_in_slack_window_hides_earlier_time(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")  # 07:00 PDT
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="02:15")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="08:00")
    t = tracker(conn, "a", LA, NOW)
    assert t.last_event_at is None and t.time_stated is False


def test_null_time_row_may_restate_timed_event(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="02:15")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1)
    t = tracker(conn, "a", LA, NOW)
    assert t.last_event_at == datetime(2026, 6, 10, 9, 15, tzinfo=UTC)
    assert t.today_count == 1


# --- fix round: I1 (distinct stated times are distinct events) -------------------


def test_distinct_stated_times_add_up(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="02:15")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="04:30")
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count == 2 and t.last_24h_count == 2
    assert t.last_event_at == datetime(2026, 6, 10, 11, 30, tzinfo=UTC)


def test_same_instant_rows_collapse_to_max(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="02:15")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 2, time_text="0215")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="2:15 AM")
    assert tracker(conn, "a", LA, NOW).today_count == 2


def test_summary_row_larger_than_timed_sum_wins(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="02:15")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="04:30")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 3)
    assert tracker(conn, "a", LA, NOW).today_count == 3


def test_untimed_rows_in_one_note_never_sum(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 2)
    brady(conn, "d1", "2026-06-10T14:00:00Z", 2)
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="overnight")
    assert tracker(conn, "a", LA, NOW).today_count == 2


def test_timed_notes_on_same_day_take_max_not_sum(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="02:15")
    note(conn, "d2", "2026-06-10T15:00:00Z")
    brady(conn, "d2", "2026-06-10T15:00:00Z", 1, time_text="04:30")
    assert tracker(conn, "a", LA, NOW).today_count == 1


# --- fix round: I3 (only charting roles assert zero) -----------------------------


@pytest.mark.parametrize(
    "role", ["physician_neonatology", "physician_other", "nurse", "respiratory_therapy"]
)
def test_charting_role_note_without_rows_is_zero(conn, role):
    note(conn, "d1", "2026-06-10T14:00:00Z", role=role)
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count == 0 and t.last_24h_count == 0


@pytest.mark.parametrize("role", ["speech_therapy", "lactation", "other", "unknown", None])
def test_other_role_note_without_rows_is_not_stated(conn, role):
    note(conn, "d1", "2026-06-10T14:00:00Z", role=role)
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count is None and t.last_24h_count is None
    assert strip_counts(t)[-1] is None


def test_other_role_note_with_rows_counts(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z", role="occupational_therapy")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 2)
    assert tracker(conn, "a", LA, NOW).today_count == 2


def test_other_role_note_with_explicit_zero_row_is_zero(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z", role="speech_therapy")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 0)
    assert tracker(conn, "a", LA, NOW).today_count == 0


def test_mixed_roles_day_is_zero_when_a_charting_note_exists(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z", role="lactation")
    note(conn, "d2", "2026-06-10T15:00:00Z", role="nurse")
    assert tracker(conn, "a", LA, NOW).today_count == 0


# --- fix round: I4 (period_text) -------------------------------------------------


@pytest.mark.parametrize(
    "period",
    [
        "overnight", "Overnight", "last night", "today", "this shift", "past 24 hours",
        "24 hours", "12 hours", "past 8 hours", "last 12 hrs", "6 hours", "since midnight",
        " over the past 24 hours ",
    ],
)
def test_short_periods_count(conn, period):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 3, period_text=period)
    assert tracker(conn, "a", LA, NOW).today_count == 3


@pytest.mark.parametrize(
    "period",
    [
        "past 7 days", "this week", "past 48 hours", "36 hours", "25 hours", "since admission",
        "since Monday", "2 days", "yesterday and today", "0 hours", "recently", "",
    ],
)
def test_long_or_unclear_periods_excluded(conn, period):
    note(conn, "d1", "2026-06-10T14:00:00Z", role="physician_neonatology")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 6, period_text=period)
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count is None and t.last_24h_count is None
    assert strip_counts(t)[-1] is None


def test_excluded_row_beside_counted_row(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 6, period_text="past 7 days")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, period_text="overnight")
    assert tracker(conn, "a", LA, NOW).today_count == 1


def test_excluded_rows_override_charting_zero_on_same_day(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z", role="nurse")
    note(conn, "d2", "2026-06-10T15:00:00Z", role="physician_neonatology")
    brady(conn, "d2", "2026-06-10T15:00:00Z", 6, period_text="past 7 days")
    assert tracker(conn, "a", LA, NOW).today_count is None


def test_excluded_row_events_hide_time(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="02:15")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 6, period_text="past 7 days")
    assert tracker(conn, "a", LA, NOW).last_event_at is None


# --- fix round: M1/M2 (naive datetimes) ------------------------------------------


def test_naive_now_raises(conn):
    with pytest.raises(ValueError, match="timezone-aware"):
        tracker(conn, "a", LA, datetime(2026, 6, 10, 9, 15))


def test_naive_note_time_raises(conn):
    note(conn, "d1", "2026-06-10T14:00:00")
    with pytest.raises(ValueError, match="timezone-aware"):
        tracker(conn, "a", LA, NOW)


def test_event_time_naive_written_raises():
    with pytest.raises(ValueError, match="timezone-aware"):
        event_time("02:15", datetime(2026, 6, 10, 14), LA)


# --- fix round: boundary survivors -----------------------------------------------


def test_last_24h_window_boundaries(conn):
    note(conn, "d1", "2026-06-09T16:15:00Z")  # exactly 24 h before NOW: in
    brady(conn, "d1", "2026-06-09T16:15:00Z", 5)
    note(conn, "d2", "2026-06-09T16:14:59Z")  # 24 h + 1 s: out
    brady(conn, "d2", "2026-06-09T16:14:59Z", 8)
    note(conn, "d3", "2026-06-09T15:45:00Z")  # 24 h 30 min: out
    brady(conn, "d3", "2026-06-09T15:45:00Z", 9)
    assert tracker(conn, "a", LA, NOW).last_24h_count == 5


def test_evening_note_uses_local_date_not_utc_date(conn):
    # 2026-06-10 20:00 PDT is 2026-06-11 03:00Z. "21:00" is 1 h after the note on its
    # local date (ambiguous); on the UTC date it would wrongly become 06-10 21:00 PDT.
    now = datetime(2026, 6, 11, 5, 0, tzinfo=UTC)
    note(conn, "d1", "2026-06-11T03:00:00Z")
    brady(conn, "d1", "2026-06-11T03:00:00Z", 1, time_text="21:00")
    t = tracker(conn, "a", LA, now)
    assert t.last_event_at is None
    assert t.today_count == 1 and t.strip_7d[-1] == (date(2026, 6, 10), 1)


def test_evening_note_time_placed_on_local_date(conn):
    now = datetime(2026, 6, 11, 5, 0, tzinfo=UTC)
    note(conn, "d1", "2026-06-11T03:00:00Z")  # 06-10 20:00 PDT
    brady(conn, "d1", "2026-06-11T03:00:00Z", 1, time_text="19:30")
    assert tracker(conn, "a", LA, now).last_event_at == datetime(2026, 6, 11, 2, 30, tzinfo=UTC)


def test_event_exactly_at_note_time_is_accepted(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")  # 07:00 PDT
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="07:00")
    assert tracker(conn, "a", LA, NOW).last_event_at == datetime(2026, 6, 10, 14, 0, tzinfo=UTC)


def test_negative_counts_ignored(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z", role="speech_therapy")
    brady(conn, "d1", "2026-06-10T14:00:00Z", -3, time_text="02:15")
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count is None and t.last_event_at is None
