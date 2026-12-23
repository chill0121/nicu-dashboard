# ruff: noqa: F811
"""The "What changed" part of the stay summary (invented data only)."""

import html as htmllib
import json
import re
from datetime import timedelta

from nicu.summary import store
from nicu.summary.store import SummaryRow
from tests.web.test_task7b import NOW, empty, get, text_of  # noqa: F401

NEW = {"text": "Feeds went from 24 to 22 calories.", "refs": ["note:x"]}


def save(conn, whats_new, since, previous=1):
    facts = {"whats_new": whats_new, "progress": [{"text": "Growing well.", "refs": ["note:x"]}],
             "concerns": [], "goals": [], "questions_for_team": []}
    if previous:
        day = (NOW - timedelta(days=previous)).date().isoformat()
        store.save(conn, SummaryRow("twin_a", day, "m", "summary-v3", "ok", json.dumps(facts),
                                    since and since.isoformat(), 1, 1, 0.1, NOW.isoformat(), 1))
    store.save(conn, SummaryRow("twin_a", NOW.date().isoformat(), "m", "summary-v3", "ok",
                                json.dumps(facts), NOW.isoformat(), 1, 1, 0.1, NOW.isoformat(), 1,
                                since_at=since and since.isoformat()))


def summary(conn, cfg):
    html = htmllib.unescape(get(conn, cfg, "/patient/twin_a").text)
    sec = re.search(r'<section id="summary".*?</section>', html, re.DOTALL).group(0)
    return sec.split("Show full summary")[0], sec


def test_what_changed_is_shown_first_and_the_rest_is_folded(empty):
    conn, cfg = empty
    save(conn, [NEW], NOW - timedelta(days=1))
    top, sec = summary(conn, cfg)
    assert "What changed since yesterday's summary" in text_of(top) and "24 to 22" in top
    assert "Growing well." not in top and "Growing well." in sec


def test_the_heading_names_the_previous_summary_not_its_newest_note(empty):
    conn, cfg = empty
    save(conn, [NEW], NOW - timedelta(days=2))  # yesterday's summary covered notes to the day before
    assert "What changed since yesterday's summary" in text_of(summary(conn, cfg)[0])


def test_an_older_previous_summary_is_named_by_its_day(empty):
    conn, cfg = empty
    save(conn, [NEW], NOW - timedelta(days=4), previous=3)
    then = NOW - timedelta(days=3)
    assert f"What changed since the summary of {then:%b} {then.day}" in text_of(summary(conn, cfg)[0])


def test_the_first_summary_says_it_looks_back_a_day(empty):
    conn, cfg = empty
    save(conn, [NEW], NOW - timedelta(days=1), previous=0)
    assert "What changed in the last day" in summary(conn, cfg)[0]


def test_nothing_new_is_said_plainly(empty):
    conn, cfg = empty
    save(conn, [], NOW - timedelta(days=1))
    assert "Nothing new stated in the notes" in text_of(summary(conn, cfg)[0])


def test_summaries_from_before_v3_look_as_they_did(empty):
    conn, cfg = empty
    save(conn, [], None)
    top, _ = summary(conn, cfg)
    assert "What changed" not in top and "Growing well." in top
