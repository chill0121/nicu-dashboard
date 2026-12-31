"""The summary gets the same daily share by mouth as the pages (invented data only)."""
from datetime import UTC, datetime

import pytest

from nicu.summary.prompt import MAX_TOKENS, SYSTEM_PROMPT
from nicu.summary.runner import ASSUMED_OUTPUT_TOKENS
from nicu.summary.timeline import build_timeline
from tests.summary.helpers import NOW, TZ, add_note, make_db

TABLE = """Date | 12/08/26 0700 - 12/09/26 0659 | 12/09/26 0700 - 12/10/26 0659
Shift | 0700-1459 | 1500-2259 | 2300-0659 | 24 Hour Total | 0700-1459 | 1500-2259 | 2300-0659 | 24 Hour Total
P.O.(mL/kg) | 60(20) | 58(19) | 58(19) | 176(58) | 20(6) | | | 20(6)
Shift Total(mL/kg) | 134(44) | 133(44) | 133(44) | 400(132) | 100(33) | | | 100(33)
"""


@pytest.fixture
def conn(tmp_path):
    return make_db(tmp_path)


def oral(conn, doc, at, percent, period, quote="q", ml=None):
    conn.execute("INSERT INTO oral_totals VALUES ('a',?,?,?,?,?,?)", (doc, at, ml, percent, period, quote))
    conn.commit()


def lines(conn):
    return {t.ref: t.text for t in build_timeline(conn, "a", TZ, NOW) if t.kind == "oral"}


def test_the_table_beats_a_rounded_line(conn):
    add_note(conn, "a", "p", "2026-12-09T20:00:00Z", TABLE, role="physician_neonatology")
    oral(conn, "p", "2026-12-09T20:00:00Z", 50, "not_stated", "taking ~50% PO")
    assert lines(conn) == {"oral:2026-12-09": "By mouth: 44%, 176 of 400 mL in the 24 h to 7 AM"}


def test_a_stated_day_beats_a_later_rounded_line_which_alone_says_about(conn):
    oral(conn, "a1", "2026-12-08T18:00:00Z", 57, "24h")
    oral(conn, "a2", "2026-12-08T22:00:00Z", 50, "not_stated")
    oral(conn, "a3", "2026-12-09T22:00:00Z", 50, "not_stated")
    assert lines(conn) == {"oral:2026-12-08": "By mouth: 57%", "oral:2026-12-09": "By mouth: about 50%"}


def test_a_night_notes_past_24_hours_and_the_doctors_day_are_one_line(conn):
    oral(conn, "n", "2026-12-09T14:10:00Z", 45, "24h", "45% in the past 24 hours")  # 6:10 AM
    add_note(conn, "a", "p", "2026-12-09T20:00:00Z", TABLE, role="physician_neonatology")
    assert list(lines(conn)) == ["oral:2026-12-09"] and "176 of 400" in lines(conn)["oral:2026-12-09"]


def test_nothing_after_today_and_amounts_alone_are_kept(conn):
    oral(conn, "v", "2026-12-09T18:00:00Z", None, "24h", ml=54)
    assert lines(conn) == {"oral:2026-12-09": "By mouth: 54 mL in 24 h"}
    assert all(t.day <= datetime(2026, 12, 10, tzinfo=UTC).date() for t in build_timeline(conn, "a", TZ, NOW))


def test_there_is_room_for_a_full_answer():
    assert MAX_TOKENS == 8000 and ASSUMED_OUTPUT_TOKENS == 4000
    assert "rounded" in SYSTEM_PROMPT
