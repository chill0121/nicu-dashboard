# ruff: noqa: F811
"""Follow-ups dated more than two weeks away sit apart from what needs attention now (invented data)."""
import re
from datetime import timedelta

from nicu.web.views import build_detail, build_overview
from tests.web.test_path_home import ago, put
from tests.web.test_task7b import NOW, empty, get, text_of  # noqa: F401


def visit_in(conn, days, topic="clinic_visit", doc=None):
    day = (NOW + timedelta(days=days)).date()
    text = f"{day.month}/{day.day}/{day.year}"
    put(conn, "note_events", doc_id=doc or f"d{days}", at=ago(hours=3), category="test_planned", needs_followup=1,
        quote=f"Booked for {text}", due_text=text, topic=topic)


def fu(conn, cfg):
    return re.search(r'<section id="followups".*?</section>', get(conn, cfg, "/patient/twin_a").text, re.DOTALL).group(0)


def test_far_dates_are_later_and_near_ones_are_not(empty):
    conn, cfg = empty
    visit_in(conn, 14, "eye_exam")
    visit_in(conn, 15)
    vm = build_detail(conn, cfg, "twin_a", NOW)
    assert [f.later for f in vm.followups] == [False, True] and vm.unreviewed_followups == 1
    assert build_overview(conn, cfg, NOW).followup_count == 1
    html = fu(conn, cfg)
    assert "1 to follow up on" in text_of(html)
    later = html.split("Later</h3>")[1]
    assert "followup-later" in later and "&#9888;" not in later and "Mark reviewed" in later


def test_only_later_items_raise_no_alert(empty):
    conn, cfg = empty
    visit_in(conn, 200)
    html = fu(conn, cfg)
    assert "is-open-items" not in html and "Nothing due soon" in html and "1 later date" in text_of(html)
    home = get(conn, cfg, "/").text
    assert "banner-alert" not in home and "Nothing to follow up on right now." in home


def test_an_undated_item_is_never_later(empty):
    conn, cfg = empty
    put(conn, "note_events", doc_id="d", at=ago(hours=3), category="test_planned", needs_followup=1,
        quote="Repeat the scan", topic="other")
    assert [f.later for f in build_detail(conn, cfg, "twin_a", NOW).followups] == [False]
