"""Events that needed help, days with events but no count, and separate nursing shifts."""
from datetime import date

from nicu.derive.brady import period_is_short, tracker
from tests.derive.test_brady import LA, NOW, conn, note, some  # noqa: F401
from tests.derive.test_brady import brady as row

D9 = date(2026, 6, 9)
EARLY, DAY, LATE = "2026-06-09T13:00:00Z", "2026-06-10T01:30:00Z", "2026-06-10T05:30:00Z"  # 6 AM, 6:30 PM, 10:30 PM


def help_row(conn, doc, stim):  # noqa: F811
    conn.execute("UPDATE brady_events SET stimulation=? WHERE doc_id=?", (stim, doc))
    conn.commit()


def count_on(t, day):
    return dict(t.strip_7d)[day]


def test_touch_or_another_intervention_is_help_and_self_resolved_is_not(conn):  # noqa: F811
    for i, stim in enumerate(("tactile", "other", "none", "not_stated")):
        at = f"2026-06-0{5 + i}T20:00:00Z"
        note(conn, f"d{i}", at)
        row(conn, f"d{i}", at, 1, stated=1, quote=f"q{i}")
        help_row(conn, f"d{i}", stim)
    t = tracker(conn, "a", LA, NOW)
    assert t.helped_7d == {date(2026, 6, 5), date(2026, 6, 6)}
    assert t.last_helped_day == date(2026, 6, 6)


def test_a_dated_event_in_an_old_note_can_be_the_last_that_needed_help(conn):  # noqa: F811
    at = "2026-06-08T20:00:00Z"
    note(conn, "d", at, role="physician_neonatology")
    row(conn, "d", at, None, stated=0, date_text="5/30", quote="last event 5/30, repositioned")
    help_row(conn, "d", "other")
    t = tracker(conn, "a", LA, NOW)
    assert t.last_helped_day == date(2026, 5, 30) and t.helped_7d == set()


def test_a_count_beside_uncounted_events_is_a_minimum(conn):  # noqa: F811
    note(conn, "d", EARLY)
    row(conn, "d", EARLY, 1, stated=1, quote="1x brady")
    some(conn, "d", EARLY, quote="occasional brady")
    t = tracker(conn, "a", LA, NOW)
    assert count_on(t, D9) == 1 and t.uncounted_7d == {D9}


def test_counts_from_separate_nursing_shifts_add_up(conn):  # noqa: F811
    for doc, at, q in (("n", EARLY, "2 events"), ("d", DAY, "one event")):
        note(conn, doc, at)
        row(conn, doc, at, 2 if doc == "n" else 1, stated=1, quote=q)
    assert count_on(tracker(conn, "a", LA, NOW), D9) == 3


def test_two_notes_of_one_shift_do_not_add_up(conn):  # noqa: F811
    note(conn, "a1", "2026-06-10T00:00:00Z")
    row(conn, "a1", "2026-06-10T00:00:00Z", 1, stated=1, quote="one event")
    note(conn, "a2", DAY)
    row(conn, "a2", DAY, 2, stated=1, quote="two events")
    assert count_on(tracker(conn, "a", LA, NOW), D9) == 2


def test_the_same_words_in_a_second_shift_are_taken_as_copied(conn):  # noqa: F811
    for doc, at in (("n", EARLY), ("d", DAY)):
        note(conn, doc, at)
        row(conn, doc, at, 2, stated=1, quote="two events")
    assert count_on(tracker(conn, "a", LA, NOW), D9) == 2


def test_no_adding_near_shift_change_with_a_time_a_period_or_a_doctors_note(conn):  # noqa: F811
    note(conn, "n", EARLY)
    row(conn, "n", EARLY, 2, stated=1, quote="two")
    note(conn, "x", "2026-06-10T02:30:00Z")  # 7:30 PM: either shift
    row(conn, "x", "2026-06-10T02:30:00Z", 1, stated=1, quote="one")
    note(conn, "p", DAY)
    row(conn, "p", DAY, 1, stated=1, period_text="past 24 hours", quote="one in 24 h")
    note(conn, "t", DAY)
    row(conn, "t", DAY, 1, stated=1, time_text="02:15", quote="one at 0215")
    note(conn, "m", DAY, role="physician_neonatology")
    row(conn, "m", DAY, 1, stated=1, quote="one overnight")
    assert count_on(tracker(conn, "a", LA, NOW), D9) == 2


def test_one_night_shift_across_midnight_is_one_shift_in_the_last_24_h(conn):  # noqa: F811
    for doc, at, n in (("late", LATE, 1), ("early", "2026-06-10T12:00:00Z", 2)):
        note(conn, doc, at)
        row(conn, doc, at, n, stated=1, quote=doc)
    assert tracker(conn, "a", LA, NOW).last_24h_count == 2


def test_a_part_of_the_same_shift_is_a_short_period(conn):  # noqa: F811
    for phrase in ("this evening", "during shift", "during the shift", "this morning", "tonight"):
        assert period_is_short(phrase), phrase
    for phrase in ("this week", "last few evenings", "6/3 PM-6/4 AM"):
        assert not period_is_short(phrase), phrase
    note(conn, "n", EARLY, role="unknown")
    row(conn, "n", EARLY, 2, stated=1, period_text="this evening", quote="2 events this evening")
    assert count_on(tracker(conn, "a", LA, NOW), D9) == 2


def test_a_fragment_of_a_counted_sentence_is_the_same_event(conn):  # noqa: F811
    note(conn, "n", EARLY)
    row(conn, "n", EARLY, 1, stated=1, quote="Single brady with a dip that took some help.")
    some(conn, "n", EARLY, quote="a dip that took some help")
    conn.execute("UPDATE brady_events SET stimulation='other' WHERE count IS NULL")
    t = tracker(conn, "a", LA, NOW)
    assert count_on(t, D9) == 1 and t.uncounted_7d == set() and t.helped_7d == {D9}


def test_a_count_for_this_shift_adds_to_the_other_shift(tmp_path):
    from nicu.derive.brady import tracker
    from nicu.store.db import connect

    c = connect(tmp_path / "own")
    for doc, at, n, period in (("n", "2031-03-20T12:30:00Z", 4, "this shift"), ("d", "2031-03-21T00:30:00Z", 1, None)):
        c.execute("INSERT INTO visits VALUES ('a',?,?,'nurse')", (doc, at))
        c.execute("INSERT INTO brady_events (patient_key, doc_id, at, count, count_stated, kind, period_text, quote,"
                  " stimulation) VALUES ('a',?,?,?,1,'current',?,?,'none')", (doc, at, n, period, f"{n} events"))
    from datetime import UTC, datetime

    t = tracker(c, "a", "America/Los_Angeles", datetime(2031, 3, 21, 1, tzinfo=UTC))
    assert t.today_count == 5 and not t.today_overnight
