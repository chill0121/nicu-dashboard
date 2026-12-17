from datetime import UTC, date, datetime, timedelta

import pytest

from nicu.derive.brady import (
    SOURCE_NOTE,
    event_time,
    parse_clock,
    parse_event_date,
    since_text,
    tracker,
)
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


def brady(conn, doc, at, count, time_text=None, period_text=None, key="a",
          date_text=None, stated=None, quote="q"):
    with conn:
        conn.execute(
            "INSERT INTO brady_events (patient_key, doc_id, at, count, time_text, stimulation,"
            " period_text, quote, event_date_text, count_stated)"
            " VALUES (?,?,?,?,?,'none',?,?,?,?)",
            (key, doc, at, count, time_text, period_text, quote, date_text, stated),
        )


def status(conn, doc, at, value="none_reported", quote="No A/B/D's", key="a"):
    with conn:
        conn.execute(
            "INSERT INTO brady_status (patient_key, doc_id, at, status, quote) VALUES (?,?,?,?,?)",
            (key, doc, at, value, quote),
        )


def some(conn, doc, at, **kw):
    """An events row whose count is not stated ("occasional B/D's")."""
    brady(conn, doc, at, None, stated=0, **kw)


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


def test_note_without_brady_rows_is_not_stated(conn):
    # Task 14b: the charting-role zero is gone; silence is "not stated".
    note(conn, "d1", "2026-06-10T14:00:00Z")
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count is None and t.today_text == "not stated"
    assert strip_counts(t) == [None] * 7


def test_none_reported_note_is_zero(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    status(conn, "d1", "2026-06-10T14:00:00Z")
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count == 0 and t.today_text == "none reported"
    assert strip_counts(t) == [None] * 6 + [0]
    assert t.day_flags_7d[TODAY] == "none_reported"


def test_strip_distinguishes_zero_from_no_notes(conn):
    note(conn, "d1", "2026-06-04T18:00:00Z")  # 6 days ago, oldest strip day
    brady(conn, "d1", "2026-06-04T18:00:00Z", 4)
    note(conn, "d2", "2026-06-07T18:00:00Z")  # noted, no events
    status(conn, "d2", "2026-06-07T18:00:00Z")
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
    status(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", None)  # count_stated unknown: not an event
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


def test_last_24h_zero_needs_none_reported(conn):
    note(conn, "d1", "2026-06-10T15:00:00Z")
    assert tracker(conn, "a", LA, NOW).last_24h_count is None
    status(conn, "d1", "2026-06-10T15:00:00Z")
    t = tracker(conn, "a", LA, NOW)
    assert t.last_24h_count == 0 and t.last_24h_text == "none reported"


# --- tracker: last event time ----------------------------------------------------


def test_count_without_time_is_not_stated(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 2, period_text="overnight")
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count == 2
    assert t.time_stated is False
    assert t.last_event_at is None
    # Task 14b: the date is known, so the text says so (never an hours text)
    assert t.since_last_text == "last recorded today" and t.last_event_date == TODAY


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
    assert t.last_event_at is None and t.since_last_text == "last recorded today"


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
    assert t.last_event_at is None and t.time_stated is False
    assert t.since_last_text == "last recorded today"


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


# --- Task 14b: zero only from a verified none_reported status (role no longer matters) ---


@pytest.mark.parametrize(
    "role", ["physician_neonatology", "nurse", "speech_therapy", "lactation", "unknown", None]
)
def test_any_role_without_rows_or_status_is_not_stated(conn, role):
    note(conn, "d1", "2026-06-10T14:00:00Z", role=role)
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count is None and t.last_24h_count is None
    assert t.day_flags_7d[TODAY] == "not_stated"


@pytest.mark.parametrize("role", ["nurse", "speech_therapy", None])
def test_any_role_with_none_reported_is_zero(conn, role):
    note(conn, "d1", "2026-06-10T14:00:00Z", role=role)
    status(conn, "d1", "2026-06-10T14:00:00Z")
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count == 0 and t.last_24h_count == 0


@pytest.mark.parametrize(
    ("value", "quote"),
    [("not_mentioned", None), ("events", None), ("none_reported", None),
     ("none_reported", ""), ("weird", "No events")],
)
def test_unverified_or_other_status_is_not_zero(conn, value, quote):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    status(conn, "d1", "2026-06-10T14:00:00Z", value, quote)
    assert tracker(conn, "a", LA, NOW).today_count is None


def test_status_of_unknown_note_or_other_patient_ignored(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    status(conn, "orphan", "2026-06-10T14:00:00Z")
    status(conn, "d1", "2026-06-10T14:00:00Z", key="b")
    assert tracker(conn, "a", LA, NOW).today_count is None


def test_other_role_note_with_rows_counts(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z", role="occupational_therapy")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 2)
    assert tracker(conn, "a", LA, NOW).today_count == 2


def test_explicit_zero_count_row_is_not_an_event(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z", role="speech_therapy")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 0)
    assert tracker(conn, "a", LA, NOW).today_count is None
    status(conn, "d1", "2026-06-10T14:00:00Z")
    assert tracker(conn, "a", LA, NOW).today_count == 0


def test_none_reported_and_events_same_day_events_win(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    status(conn, "d1", "2026-06-10T14:00:00Z")
    note(conn, "d2", "2026-06-10T15:00:00Z")
    brady(conn, "d2", "2026-06-10T15:00:00Z", 2)
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count == 2 and t.day_flags_7d[TODAY] == "count"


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


def test_excluded_rows_override_none_reported_on_same_day(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z", role="nurse")
    status(conn, "d1", "2026-06-10T14:00:00Z")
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
    status(conn, "d1", "2026-06-10T14:00:00Z", "not_mentioned", None)
    brady(conn, "d1", "2026-06-10T14:00:00Z", -3, time_text="02:15")
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count is None and t.last_event_at is None


# --- Task 14b: event dates -------------------------------------------------------

NOTE_DAY = date(2026, 6, 10)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("6/8", date(2026, 6, 8)),
        ("06/08", date(2026, 6, 8)),
        ("6-8", date(2026, 6, 8)),
        ("06-08", date(2026, 6, 8)),
        ("Jun 8", date(2026, 6, 8)),
        ("June 8", date(2026, 6, 8)),
        ("jun 8th", date(2026, 6, 8)),
        ("on 6/8", date(2026, 6, 8)),
        ("Jun. 8", date(2026, 6, 8)),
        (" 6/10 ", NOTE_DAY),  # the note's own day
        ("6/8/26", date(2026, 6, 8)),
        ("6/8/2026", date(2026, 6, 8)),
        ("Dec 13", None),  # previous year: more than 60 days before
        ("4/11", date(2026, 4, 11)),  # exactly 60 days before
        ("4/10", None),  # 61 days before
        ("6/11", None),  # after the note date -> previous year -> > 60 days
        ("2/30", None),
        ("13/1", None),
        ("0/5", None),
        ("6/0", None),
        ("yesterday", None),
        ("", None),
        (None, None),
        ("6/8 and 6/9", None),  # two different dates
        ("6/8 at 0300", date(2026, 6, 8)),  # fix round I7: date inside longer text
        ("Monday 6/8", date(2026, 6, 8)),
        ("6.8", date(2026, 6, 8)),
        ("Last recorded B/D event on 6/8", date(2026, 6, 8)),
        ("on June 8 at 0300", date(2026, 6, 8)),
        ("6/8 and again 6/8", date(2026, 6, 8)),  # the same date twice
        ("16/8", None),
        ("6/8/2026 0300", date(2026, 6, 8)),
        ("6/8/25", None),  # explicit year: more than 60 days
        ("6/11/26", None),  # explicit year after the note date
        ("６/８", None),  # fullwidth digits
        ("6/:8", date(2026, 6, 8)),  # task 15: a stray colon after the slash
        ("12/:07", None),  # Dec 7 is after the note day (Jun 10) in the same year: rolls back
        ("02:15", None),  # a clock time is not a date
    ],
)
def test_parse_event_date(text, expected):
    assert parse_event_date(text, NOTE_DAY) == expected


def test_parse_event_date_year_rollover():
    assert parse_event_date("Dec 30", date(2027, 1, 5)) == date(2026, 12, 30)
    assert parse_event_date("12/30", date(2027, 1, 5)) == date(2026, 12, 30)
    assert parse_event_date("1/5", date(2027, 1, 5)) == date(2027, 1, 5)


def test_dated_row_is_attributed_to_its_date(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    status(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, date_text="6/8")
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count == 0  # the none statement covers today; the event was on 6/8
    assert dict(t.strip_7d)[date(2026, 6, 8)] == 1
    assert t.day_flags_7d[date(2026, 6, 8)] == "count"


def test_copy_forward_dated_row_dedupes_by_max(conn):
    for i, doc in enumerate(("d1", "d2", "d3")):
        at = f"2026-06-{8 + i:02d}T18:00:00Z"
        note(conn, doc, at)
        brady(conn, doc, at, 1, date_text="6/8")
    note(conn, "d0", "2026-06-08T15:00:00Z")
    brady(conn, "d0", "2026-06-08T15:00:00Z", 1)  # the original, undated on its own day
    t = tracker(conn, "a", LA, NOW)
    strip = dict(t.strip_7d)
    assert strip[date(2026, 6, 8)] == 1
    assert strip[date(2026, 6, 9)] is None and strip[TODAY] is None
    assert t.today_count is None and t.last_24h_count is None


def test_dated_old_event_never_raises_today_or_last_24h(conn):
    note(conn, "d1", "2026-06-10T15:00:00Z")
    status(conn, "d1", "2026-06-10T15:00:00Z")
    brady(conn, "d1", "2026-06-10T15:00:00Z", 3, date_text="6/7")
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count == 0 and t.last_24h_count == 0


def test_dated_row_in_last_24h_counts_when_its_date_is_in_window(conn):
    note(conn, "d1", "2026-06-10T15:00:00Z")
    brady(conn, "d1", "2026-06-10T15:00:00Z", 2, date_text="6/10")
    brady(conn, "d1", "2026-06-10T15:00:00Z", 1, date_text="6/9")  # window starts 6/9 09:15
    t = tracker(conn, "a", LA, NOW)
    assert t.last_24h_count == 2 and t.today_count == 2


def test_dated_row_from_a_later_note_raises_an_earlier_day(conn):
    note(conn, "d1", "2026-06-08T18:00:00Z")
    status(conn, "d1", "2026-06-08T18:00:00Z")
    note(conn, "d2", "2026-06-09T18:00:00Z")
    brady(conn, "d2", "2026-06-09T18:00:00Z", 1, date_text="6/8")
    assert dict(tracker(conn, "a", LA, NOW).strip_7d)[date(2026, 6, 8)] == 1


def test_max_not_sum_across_dated_and_undated_rows_same_day(conn):
    note(conn, "d1", "2026-06-08T18:00:00Z")
    brady(conn, "d1", "2026-06-08T18:00:00Z", 2)
    note(conn, "d2", "2026-06-09T18:00:00Z")
    brady(conn, "d2", "2026-06-09T18:00:00Z", 1, date_text="6/8")
    brady(conn, "d2", "2026-06-09T18:00:00Z", 3, date_text="Jun 8")
    assert dict(tracker(conn, "a", LA, NOW).strip_7d)[date(2026, 6, 8)] == 3


@pytest.mark.parametrize("text", ["last Tuesday", "4/1"])  # unparseable; > 60 days old
def test_undatable_row_counts_nowhere_and_does_not_block_zero(conn, text):
    # fix round I7: an undatable row is ignored (and counted in undatable_rows)
    note(conn, "d1", "2026-06-10T14:00:00Z")
    status(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, date_text=text)
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count == 0 and t.day_flags_7d[TODAY] == "none_reported"
    assert strip_counts(t) == [None] * 6 + [0]
    assert t.undatable_rows == 1


def test_undatable_rows_counter_counts_only_rows_with_unusable_dates(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, date_text="6/8")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1)
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, date_text="soon")
    brady(conn, "orphan", "2026-06-10T14:00:00Z", 1, date_text="soon")  # no visit: ignored
    assert tracker(conn, "a", LA, NOW).undatable_rows == 1


def test_old_copy_forward_date_with_daily_none_reported(conn):
    # review I7 probe: every MD note copies "Last recorded B/D event on <70 days ago>",
    # every RN note says "No A/B/D's": all 7 days are none reported.
    for i in range(7):
        day = f"2026-06-{4 + i:02d}"
        note(conn, f"md{i}", f"{day}T16:00:00Z", role="physician_neonatology")
        brady(conn, f"md{i}", f"{day}T16:00:00Z", 1, date_text="4/1",
              quote="Last recorded B/D event on 4/1")
        note(conn, f"rn{i}", f"{day}T15:00:00Z")
        status(conn, f"rn{i}", f"{day}T15:00:00Z")
    t = tracker(conn, "a", LA, NOW)
    assert list(t.day_flags_7d.values()) == ["none_reported"] * 7
    assert strip_counts(t) == [0] * 7 and t.today_text == "none reported"
    assert t.undatable_rows == 7


# --- Task 14b: count not stated --------------------------------------------------


def test_some_count_not_stated_day(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    status(conn, "d1", "2026-06-10T14:00:00Z")  # "none" elsewhere is outweighed by events
    some(conn, "d1", "2026-06-10T14:00:00Z")
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count is None
    assert t.today_text == "events noted, count not stated"
    assert t.day_flags_7d[TODAY] == "some_count_not_stated"
    assert t.last_24h_count is None and t.last_24h_text == "events noted, count not stated"
    assert strip_counts(t)[-1] is None


def test_stated_count_beats_count_not_stated(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    some(conn, "d1", "2026-06-10T14:00:00Z")
    note(conn, "d2", "2026-06-10T15:00:00Z")
    brady(conn, "d2", "2026-06-10T15:00:00Z", 2)
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count == 2 and t.day_flags_7d[TODAY] == "count"
    assert t.today_text == "2 events"


def test_one_event_text(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1)
    assert tracker(conn, "a", LA, NOW).today_text == "1 event"


def test_count_stated_true_with_null_count_is_ignored(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", None, stated=1)
    assert tracker(conn, "a", LA, NOW).day_flags_7d[TODAY] == "not_stated"


def test_day_flags_cover_the_strip(conn):
    note(conn, "d1", "2026-06-05T18:00:00Z")
    brady(conn, "d1", "2026-06-05T18:00:00Z", 2)
    note(conn, "d2", "2026-06-06T18:00:00Z")
    status(conn, "d2", "2026-06-06T18:00:00Z")
    note(conn, "d3", "2026-06-07T18:00:00Z")
    some(conn, "d3", "2026-06-07T18:00:00Z")
    note(conn, "d4", "2026-06-08T18:00:00Z", role="lactation")
    status(conn, "d4", "2026-06-08T18:00:00Z", "not_mentioned", None)
    t = tracker(conn, "a", LA, NOW)
    assert list(t.day_flags_7d) == [d for d, _ in t.strip_7d]
    assert list(t.day_flags_7d.values()) == [
        "not_stated", "count", "none_reported", "some_count_not_stated",
        "not_stated", "not_stated", "not_stated",
    ]
    assert strip_counts(t) == [None, 2, 0, None, None, None, None]


# --- Task 14b: last event date ---------------------------------------------------


def test_date_only_last_event_text(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    status(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, date_text="6/7")
    t = tracker(conn, "a", LA, NOW)
    assert t.last_event_date == date(2026, 6, 7)
    assert t.last_event_at is None and t.time_stated is False
    assert t.since_last_text == "last recorded 3 days ago"


def test_date_only_yesterday_and_today(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, date_text="6/9")
    t = tracker(conn, "a", LA, NOW)
    assert t.since_last_text == "last recorded yesterday"
    some(conn, "d1", "2026-06-10T14:00:00Z")  # undated: the note's own day
    t = tracker(conn, "a", LA, NOW)
    assert t.last_event_date == TODAY and t.since_last_text == "last recorded today"


def test_last_event_date_is_the_latest_attributed_date(conn):
    note(conn, "d1", "2026-06-06T18:00:00Z")
    brady(conn, "d1", "2026-06-06T18:00:00Z", 2)
    note(conn, "d2", "2026-06-10T14:00:00Z")
    brady(conn, "d2", "2026-06-10T14:00:00Z", 1, date_text="6/4")  # copy-forward of older
    assert tracker(conn, "a", LA, NOW).last_event_date == date(2026, 6, 6)


def test_no_events_means_no_last_event_date(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    status(conn, "d1", "2026-06-10T14:00:00Z")
    t = tracker(conn, "a", LA, NOW)
    assert t.last_event_date is None and t.since_last_text is None


def test_excluded_row_in_later_note_hides_last_event_date(conn):
    note(conn, "d1", "2026-06-07T18:00:00Z")
    brady(conn, "d1", "2026-06-07T18:00:00Z", 1)
    note(conn, "d2", "2026-06-10T14:00:00Z")
    brady(conn, "d2", "2026-06-10T14:00:00Z", 5, period_text="past 7 days")
    t = tracker(conn, "a", LA, NOW)
    assert t.last_event_date is None and t.since_last_text is None


def test_precise_time_keeps_hours_text_and_date(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="02:15")
    t = tracker(conn, "a", LA, NOW)
    assert t.since_last_text == "7 h" and t.time_stated is True
    assert t.last_event_date == TODAY


def test_dated_row_with_time_is_placed_on_its_date(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="23:10", date_text="6/8")
    t = tracker(conn, "a", LA, NOW)
    assert t.last_event_at == datetime(2026, 6, 9, 6, 10, tzinfo=UTC)  # 6/8 23:10 PDT
    assert dict(t.strip_7d)[date(2026, 6, 8)] == 1


def test_dated_row_with_time_after_the_note_has_no_instant(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")  # 07:00 PDT
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="23:10", date_text="6/10")
    t = tracker(conn, "a", LA, NOW)
    assert t.last_event_at is None and t.since_last_text == "last recorded today"


def test_older_dated_restatement_does_not_hide_newer_time(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="02:15")
    note(conn, "d2", "2026-06-10T15:00:00Z")
    brady(conn, "d2", "2026-06-10T15:00:00Z", 1, date_text="6/8")  # copy-forward, older date
    t = tracker(conn, "a", LA, NOW)
    assert t.last_event_at == datetime(2026, 6, 10, 9, 15, tzinfo=UTC)


def test_newer_dated_untimed_event_hides_older_time(conn):
    note(conn, "d1", "2026-06-09T14:00:00Z")
    brady(conn, "d1", "2026-06-09T14:00:00Z", 1, time_text="02:15")
    note(conn, "d2", "2026-06-10T15:00:00Z")
    brady(conn, "d2", "2026-06-10T15:00:00Z", 1, date_text="6/10")
    t = tracker(conn, "a", LA, NOW)
    assert t.last_event_at is None and t.since_last_text == "last recorded today"


@pytest.mark.parametrize(("count", "hidden"), [(1, False), (2, True), (None, True)])
def test_same_date_untimed_row_hides_time_unless_a_restatement(conn, count, hidden):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="02:15")
    note(conn, "d2", "2026-06-10T15:00:00Z")
    brady(conn, "d2", "2026-06-10T15:00:00Z", count, date_text="6/10",
          stated=0 if count is None else 1)
    t = tracker(conn, "a", LA, NOW)
    assert (t.last_event_at is None) is hidden


def test_untimed_some_row_in_later_note_hides_time(conn):
    note(conn, "d1", "2026-06-10T14:00:00Z")
    brady(conn, "d1", "2026-06-10T14:00:00Z", 1, time_text="02:15")
    note(conn, "d2", "2026-06-10T15:00:00Z")
    some(conn, "d2", "2026-06-10T15:00:00Z")
    assert tracker(conn, "a", LA, NOW).last_event_at is None


def test_undatable_row_hides_neither_time_nor_date(conn):
    note(conn, "d1", "2026-06-09T14:00:00Z")
    brady(conn, "d1", "2026-06-09T14:00:00Z", 1, time_text="02:15")
    note(conn, "d2", "2026-06-10T15:00:00Z")
    brady(conn, "d2", "2026-06-10T15:00:00Z", 1, date_text="last Tuesday")
    t = tracker(conn, "a", LA, NOW)
    assert t.last_event_at == datetime(2026, 6, 9, 9, 15, tzinfo=UTC)
    assert t.last_event_date == date(2026, 6, 9)


# --- fix round I6: undated physician copy-forward ---------------------------------


MD = "physician_neonatology"


def test_md_copy_forward_line_counts_on_first_day_only(conn):
    for i, day in enumerate(("2026-06-07", "2026-06-08", "2026-06-09")):
        note(conn, f"md{i}", f"{day}T17:00:00Z", role=MD)
        quote = "Had 2 A/B/D's overnight requiring stim" if i != 1 else \
            "  had 2 a/b/d's overnight  requiring stim. "
        brady(conn, f"md{i}", f"{day}T17:00:00Z", 2, quote=quote)
    t = tracker(conn, "a", LA, NOW)
    strip = dict(t.strip_7d)
    assert strip[date(2026, 6, 7)] == 2
    assert strip[date(2026, 6, 8)] is None and strip[date(2026, 6, 9)] is None
    assert t.last_24h_count is None
    assert t.last_event_date == date(2026, 6, 7)
    assert t.since_last_text == "last recorded 3 days ago"


def test_md_copy_forward_does_not_block_a_later_none_reported(conn):
    note(conn, "md0", "2026-06-09T17:00:00Z", role=MD)
    brady(conn, "md0", "2026-06-09T17:00:00Z", 2, quote="Had 2 B/D's overnight")
    note(conn, "md1", "2026-06-10T15:00:00Z", role="physician_other")
    brady(conn, "md1", "2026-06-10T15:00:00Z", 2, quote="Had 2 B/D's overnight")
    status(conn, "md1", "2026-06-10T15:00:00Z", "events", None)
    note(conn, "rn", "2026-06-10T14:00:00Z")
    status(conn, "rn", "2026-06-10T14:00:00Z")
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count == 0 and dict(t.strip_7d)[date(2026, 6, 9)] == 2


def test_same_phrase_in_nurse_notes_counts_on_both_days(conn):
    for i, day in enumerate(("2026-06-09", "2026-06-10")):
        note(conn, f"rn{i}", f"{day}T15:00:00Z")
        brady(conn, f"rn{i}", f"{day}T15:00:00Z", 1, quote="B/D x1 - self-resolved")
    t = tracker(conn, "a", LA, NOW)
    assert strip_counts(t)[-2:] == [1, 1]


def test_nurse_phrase_then_md_same_phrase_is_not_suppressed(conn):
    note(conn, "rn", "2026-06-09T15:00:00Z")
    brady(conn, "rn", "2026-06-09T15:00:00Z", 1, quote="B/D x1")
    note(conn, "md", "2026-06-10T15:00:00Z", role=MD)
    brady(conn, "md", "2026-06-10T15:00:00Z", 1, quote="B/D x1")
    assert strip_counts(tracker(conn, "a", LA, NOW))[-2:] == [1, 1]


def test_md_same_phrase_same_day_still_counts(conn):
    note(conn, "md0", "2026-06-10T14:00:00Z", role=MD)
    brady(conn, "md0", "2026-06-10T14:00:00Z", 2, quote="Had 2 B/D's")
    note(conn, "md1", "2026-06-10T15:00:00Z", role=MD)
    brady(conn, "md1", "2026-06-10T15:00:00Z", 2, quote="Had 2 B/D's")
    assert tracker(conn, "a", LA, NOW).today_count == 2


def test_md_dated_rows_are_not_suppressed_by_quote(conn):
    note(conn, "md0", "2026-06-09T17:00:00Z", role=MD)
    brady(conn, "md0", "2026-06-09T17:00:00Z", 1, date_text="6/9", quote="B/D on 6/9")
    note(conn, "md1", "2026-06-10T15:00:00Z", role=MD)
    brady(conn, "md1", "2026-06-10T15:00:00Z", 1, date_text="6/10", quote="B/D on 6/9")
    assert strip_counts(tracker(conn, "a", LA, NOW))[-2:] == [1, 1]


def test_md_copy_forward_with_time_is_placed_on_the_first_day(conn):
    note(conn, "md0", "2026-06-09T17:00:00Z", role=MD)  # 10:00 PDT
    brady(conn, "md0", "2026-06-09T17:00:00Z", 1, time_text="02:15", quote="B/D at 02:15")
    note(conn, "md1", "2026-06-10T15:00:00Z", role=MD)
    brady(conn, "md1", "2026-06-10T15:00:00Z", 1, time_text="02:15", quote="B/D at 02:15")
    t = tracker(conn, "a", LA, NOW)
    assert t.last_event_at == datetime(2026, 6, 9, 9, 15, tzinfo=UTC)
    assert t.today_count is None


# --- fix round I8: last 24 h ------------------------------------------------------


def test_last_24h_date_only_row_counts_only_when_dated_today(conn):
    # review probe: now 09:15 PDT 6/10; yesterday's 04:00 note is outside the window,
    # today's note restates the events with yesterday's date.
    note(conn, "y", "2026-06-09T11:00:00Z")
    brady(conn, "y", "2026-06-09T11:00:00Z", 3)
    note(conn, "t", "2026-06-10T15:00:00Z")
    brady(conn, "t", "2026-06-10T15:00:00Z", 3, date_text="6/9")
    t = tracker(conn, "a", LA, NOW)
    assert t.last_24h_count is None and t.last_24h_text == "not stated"
    brady(conn, "t", "2026-06-10T15:00:00Z", 1, date_text="6/10")
    assert tracker(conn, "a", LA, NOW).last_24h_count == 1


def test_last_24h_timed_rows_use_the_time(conn):
    note(conn, "n", "2026-06-09T17:00:00Z")  # 10:00 PDT 6/9, inside the window
    brady(conn, "n", "2026-06-09T17:00:00Z", 2, time_text="09:00")  # 09:00 PDT: before it
    t = tracker(conn, "a", LA, NOW)
    assert t.last_24h_count is None
    brady(conn, "n", "2026-06-09T17:00:00Z", 1, time_text="09:30")
    assert tracker(conn, "a", LA, NOW).last_24h_count == 1


def test_last_24h_dated_row_with_time_in_window_counts(conn):
    note(conn, "t", "2026-06-10T15:00:00Z")
    brady(conn, "t", "2026-06-10T15:00:00Z", 1, time_text="23:00", date_text="6/9")
    assert tracker(conn, "a", LA, NOW).last_24h_count == 1


def test_source_tag_constant():
    assert SOURCE_NOTE == "from notes, may be incomplete"


# --- task 15: malformed date, partial-shift none ---------------------------------------


def test_malformed_colon_date_parses_like_the_plain_date():
    assert parse_event_date("12/:07", date(2026, 12, 9)) == date(2026, 12, 7)
    assert parse_event_date("12/:07", date(2026, 12, 9)) == parse_event_date("12/07", date(2026, 12, 9))
    assert parse_event_date("02:15", date(2026, 12, 9)) is None


def test_row_dated_with_malformed_date_counts_on_that_day_only(conn):
    now = datetime(2026, 12, 9, 20, 0, tzinfo=UTC)
    note(conn, "d1", "2026-12-09T18:00:00Z", role="physician_neonatology")
    brady(conn, "d1", "2026-12-09T18:00:00Z", 2, date_text="12/:07", stated=1)
    t = tracker(conn, "a", LA, now)
    by_day = dict(t.strip_7d)
    assert by_day[date(2026, 12, 7)] == 2
    assert by_day[date(2026, 12, 9)] is None and t.today_count is None


NIGHT = "2026-06-10T14:00:00Z"


def test_partial_none_is_not_a_zero(conn):
    note(conn, "d1", NIGHT)
    status(conn, "d1", NIGHT, quote="No A/B/D's on day shift")
    t = tracker(conn, "a", LA, NOW)
    assert t.today_count is None and t.day_flags_7d[TODAY] == "none_partial"
    assert t.today_text != "none reported" and t.last_24h_count is None
    assert t.last_event_at is None and t.since_last_text is None


@pytest.mark.parametrize("word", ["day shift", "night shift", "days", "nights", "this shift",
                                  "AM", "PM", "morning", "afternoon", "evening"])
def test_each_scope_word_makes_the_none_partial(conn, word):
    note(conn, "d1", NIGHT)
    status(conn, "d1", NIGHT, quote=f"No A/B/D's this {word}" if word == "AM" else f"no events {word}")
    assert tracker(conn, "a", LA, NOW).day_flags_7d[TODAY] == "none_partial"


@pytest.mark.parametrize("phrase", ["overnight", "today", "in the past 24 hours", "past 24"])
def test_whole_day_phrases_stay_none(conn, phrase):
    note(conn, "d1", NIGHT)
    status(conn, "d1", NIGHT, quote=f"No A/B/D's {phrase}")
    t = tracker(conn, "a", LA, NOW)
    assert t.day_flags_7d[TODAY] == "none_reported" and t.today_count == 0


def test_day_and_night_partial_nones_together_make_a_none(conn):
    note(conn, "d1", "2026-06-10T08:00:00Z")
    status(conn, "d1", "2026-06-10T08:00:00Z", quote="No A/B/D's on day shift")
    t = tracker(conn, "a", LA, NOW)
    assert t.day_flags_7d[TODAY] == "none_partial"
    note(conn, "d2", "2026-06-10T14:00:00Z")
    status(conn, "d2", "2026-06-10T14:00:00Z", quote="No A/B/D's on night shift")
    t = tracker(conn, "a", LA, NOW)
    assert t.day_flags_7d[TODAY] == "none_reported" and t.today_count == 0


def test_two_day_partials_do_not_make_a_none(conn):
    for i, doc in enumerate(("d1", "d2")):
        note(conn, doc, f"2026-06-10T0{8 + i}:00:00Z")
        status(conn, doc, f"2026-06-10T0{8 + i}:00:00Z", quote="No A/B/D's on days")
    assert tracker(conn, "a", LA, NOW).day_flags_7d[TODAY] == "none_partial"


def test_partial_none_never_beats_a_count_or_a_block(conn):
    note(conn, "d1", NIGHT)
    status(conn, "d1", NIGHT, quote="No A/B/D's on day shift")
    brady(conn, "d1", NIGHT, 1)
    t = tracker(conn, "a", LA, NOW)
    assert t.day_flags_7d[TODAY] == "count" and t.today_count == 1


def test_partial_none_does_not_reset_since_last_event(conn):
    note(conn, "d0", "2026-06-08T18:00:00Z")
    brady(conn, "d0", "2026-06-08T18:00:00Z", 1)
    before = tracker(conn, "a", LA, NOW)
    note(conn, "d1", NIGHT)
    status(conn, "d1", NIGHT, quote="No A/B/D's on day shift")
    after = tracker(conn, "a", LA, NOW)
    assert (after.since_last_text, after.last_event_date) == (before.since_last_text,
                                                              before.last_event_date)
    assert after.day_flags_7d[TODAY] == "none_partial"
