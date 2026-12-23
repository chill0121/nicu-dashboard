# ruff: noqa: F811
"""Phone-first overview: both twins' key facts before anything else (invented data only)."""

import re
from datetime import timedelta

from nicu.web.views import build_overview
from tests.web.test_data_fixes import add_intake, add_weight
from tests.web.test_task7b import NOW, empty, get, rule, text_of  # noqa: F401


def add_resp(conn, at, mode="nasal_cannula"):
    conn.execute(
        "INSERT INTO resp_support (patient_key, doc_id, at, mode, quote)"
        " VALUES ('twin_a','d1',?,?,'q')", (at.isoformat(), mode))
    conn.commit()


def tile(html, slot=1):
    return re.search(rf'<article class="tile twin-{slot}".*?</article>', html, re.DOTALL).group(0)


def test_overview_order_is_banner_tiles_chart_details(empty):
    conn, cfg = empty
    add_weight(conn, 1500, NOW - timedelta(days=1))
    html = get(conn, cfg, "/").text
    at = [html.index(s) for s in ('class="banner', '<section class="tiles"', 'id="h-pair"',
                                  '<div class="cards">')]
    assert at == sorted(at)


def test_tile_has_weight_feeding_breathing_brady_in_that_order(empty):
    conn, cfg = empty
    add_weight(conn, 1500, NOW - timedelta(days=1))
    add_intake(conn, NOW - timedelta(hours=3))
    add_resp(conn, NOW - timedelta(hours=27))
    t = tile(get(conn, cfg, "/").text)
    assert re.findall(r"<dt>([^<]+)", t) == ["Weight", "Feeding", "Breathing", "Brady today"]
    words = text_of(t)
    assert "328 mL" in words and "nasal cannula" in words
    assert build_overview(conn, cfg, NOW).cards[0].resp_when_text in words


def test_breathing_says_which_note_it_is_from(empty):
    conn, cfg = empty
    add_resp(conn, NOW - timedelta(hours=27))
    a, b = build_overview(conn, cfg, NOW).cards
    assert re.fullmatch(r"note yesterday · \w{3} \d{1,2}:\d{2} [AP]M", a.resp_when_text)
    assert b.resp_when_text == ""


def test_breathing_never_stated_reads_not_stated(empty):
    conn, cfg = empty
    add_weight(conn, 1500, NOW - timedelta(days=1))
    t = tile(get(conn, cfg, "/").text)
    assert "Breathing not stated" in text_of(t)


def test_tile_grid_is_two_by_two_at_every_width():
    assert 'grid-template-areas: "w f" "r b"' in rule(".tile .stats")
    assert "grid-area: r" in rule(".stats .subj-resp")


def test_quiet_brady_keeps_its_slot_beside_breathing_on_a_tile():
    assert "grid-area: b" in rule(".tile .stats .stat.is-quiet")
    assert "display: block" in rule(".tile .stats .stat.is-quiet")
