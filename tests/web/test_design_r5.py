# ruff: noqa: F811
"""Design round 5 (fixes): one column below 1100 px, one scroll offset, top safe-area cover, IDFS
scale and ask line, grouped dates, visitor entries, quiet brady row, two-line nav labels, nav after
main. Synthetic data only."""

import re
from pathlib import Path
from types import SimpleNamespace

import jinja2

from nicu.web import charts
from tests.web.test_design_r4 import CSS_CODE, WEB, _idfs_html, _scores
from tests.web.test_overview_page import PARENT, make_client
from tests.web.test_task6b import db_full, empty  # noqa: F401

JS = (WEB / "static/app.js").read_text()


def media_block(min_width: int) -> str:
    m = re.search(rf"@media \(min-width: {min_width}px\) \{{(.*?)\n\}}", CSS_CODE, re.DOTALL)
    assert m, min_width
    return m.group(1)


# 1. overview details columns --------------------------------------------------------------------
def test_detail_cards_are_one_column_until_1100px_and_tiles_keep_two():
    assert re.search(r"\.cards \{[^}]*grid-template-columns: 1fr;", CSS_CODE)
    assert ".cards" in media_block(1100) and "1fr 1fr" in media_block(1100)
    blocks = re.findall(r"@media \(min-width: 720px\) \{(.*?)\n\}", CSS_CODE, re.DOTALL)
    assert any(".tiles" in b for b in blocks) and not any(".cards" in b for b in blocks)  # a card per line


# 2. one scroll offset, current section ----------------------------------------------------------
def test_anchor_offset_comes_from_scroll_padding_alone():
    assert "scroll-margin-top" not in CSS_CODE
    assert "scroll-padding-top: calc(var(--stick-total) + var(--space-3))" in CSS_CODE


def test_section_script_is_external_and_keeps_the_tapped_chip_current():
    assert "pinned" in JS and '"click"' in JS and "getBoundingClientRect().bottom + 24" in JS
    assert "http://" not in JS and "https://" not in JS and "eval(" not in JS


def test_no_inline_script_and_csp_unchanged(db_full):
    conn, cfg = db_full
    r = make_client(conn, cfg).get("/patient/twin_a", headers=PARENT)
    assert "default-src 'self'" in r.headers["content-security-policy"]
    for m in re.finditer(r"<script([^>]*)>", r.text):
        assert 'src="/static/' in m.group(1), m.group(0)
    assert " style=" not in r.text


# 3. top safe area -------------------------------------------------------------------------------
def test_top_safe_area_band_is_covered_in_the_page_colour():
    m = re.search(r"body::before \{([^}]*)\}", CSS_CODE)
    assert m
    rule = m.group(1)
    for part in ("position: fixed", "top: 0", "height: env(safe-area-inset-top)", "background: var(--color-bg)",
                 "z-index: 11"):
        assert part in rule, part
    assert re.search(r"\.sections \{[^}]*z-index: 10", CSS_CODE)  # the cover sits above the content, not the nav


# 4. IDFS -----------------------------------------------------------------------------------------
def test_idfs_has_scale_hint_ask_line_and_no_value_by_position(empty):
    conn, cfg = empty
    _scores(conn, [(1, 4), (3, 2), (5, 1), (2, 3)])
    for path in ("/patient/twin_a", "/"):
        _, m = _idfs_html(conn, cfg, path)
        block = m.group(1)
        assert "Scores as written in the notes" in block
        assert "readiness is read on a scale of 1 to 5 and quality on 1 to 4" in block
        assert "their height means nothing" in block
        assert 'class="idfs-ask">Ask the care team what these scores mean and what comes next.' in block
        for fig in re.findall(r'<figure class="idfs-row">(.*?)</figure>', block, re.DOTALL):
            assert len(set(re.findall(r'<circle class="idfs-dot[^"]*" cx="[\d.]+" cy="([\d.]+)"', fig))) == 1


def test_idfs_scale_matches_the_range_the_extractor_accepts():
    quotes = (Path(__file__).parents[2] / "src/nicu/extract/quotes.py").read_text()
    assert "readiness 1-5, quality 1-4" in quotes
    assert "1 to 5" in (WEB / "templates/_macros.html").read_text()


def test_idfs_strip_groups_dates_and_puts_times_under_the_dots():
    days = ["Dec 14", "Dec 14", "Dec 15", "Dec 15", "Dec 16", "Dec 16"]
    svg = charts.idfs_strip([1, 1, 1, 3, 1, 1], days, name="Readiness", times=["7 AM", "7 PM"] * 3)
    assert len(re.findall(r'class="axis idfs-day"', svg)) == 3  # one date per day, not one per dot
    for d in ("Dec 14", "Dec 15", "Dec 16"):
        assert svg.count(f">{d}</text>") == 1
    assert svg.count(">7 AM</text>") == 3 and svg.count(">7 PM</text>") == 3
    assert svg.count("idfs-day-rule") == 3
    first = re.search(r'class="axis idfs-day" x="([\d.]+)"', svg)
    assert float(first.group(1)) == 48.0  # centred under the first two dots (0 to 96)
    assert "oldest to latest: 1 on Dec 14 7 AM" in svg  # text alternative keeps every date
    # a lone dot still gets its date, and a three-in-a-day run gets one
    one = charts.idfs_strip([2], ["Dec 1"], name="Quality", times=["6 PM"])
    assert one.count("idfs-day\"") == 1
    run = charts.idfs_strip([1, 2, 3], ["Dec 1"] * 3, name="Quality")
    assert run.count('class="axis idfs-day"') == 1
    assert all(int(s) >= 12 for s in re.findall(r'font-size="(\d+)"', svg))


# 5. nits -----------------------------------------------------------------------------------------
def test_visitors_are_entries_with_bold_role_and_muted_time(empty):
    conn, cfg = empty
    for i, role in enumerate(("nurse", "dietitian")):
        conn.execute("INSERT INTO visits (patient_key, doc_id, at, role) VALUES ('twin_a',?,?,?)",
                     (f"v{i}", f"2031-03-{20 + i}T10:00:00+00:00", role))
    conn.commit()
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    items = re.findall(r'<li><span class="visit-role">([^<]+)</span> <span class="visit-when muted">([^<]+)</span></li>', html)
    assert [r for r, _ in items] == ["Dietitian", "Nurse"] and all(w for _, w in items)
    assert re.search(r"\.visit-role \{[^}]*font-weight: 700", CSS_CODE) and ".visits li" in CSS_CODE


def _brady(value: str) -> str:
    env = jinja2.Environment(loader=jinja2.FileSystemLoader(WEB / "templates"))
    t = env.from_string('{% import "_macros.html" as m %}{{ m.brady_stat(c) }}')
    return t.render(c=SimpleNamespace(brady_value=value, brady_partial=False, brady_sub=""))


def test_brady_is_a_quiet_one_line_row_unless_there_is_a_count():
    assert "is-quiet" in _brady("Not in notes today") and "is-quiet" in _brady("Not in notes yet")
    assert "is-quiet" not in _brady("3 events") and "is-quiet" not in _brady("None reported")
    assert re.search(r"\.stat\.is-quiet \{[^}]*display: flex", CSS_CODE)
    assert "grid-column: 1 / -1" in CSS_CODE


def test_nav_labels_take_two_lines_and_the_bar_makes_room():
    assert re.search(r"\.nav-label \{[^}]*-webkit-line-clamp: 2", CSS_CODE)
    assert "text-overflow: ellipsis" not in re.search(r"\.nav-label \{[^}]*\}", CSS_CODE).group(0)
    assert "--tab-h: 64px" in CSS_CODE


def test_current_nav_item_focus_ring_has_a_blue_ring_beside_the_inner_one():
    m = re.search(r"a\.nav-item\.is-current:focus-visible \{([^}]*)\}", CSS_CODE)
    assert "inset 0 0 0 5px var(--color-primary)" in m.group(1) and "outline: 3px solid var(--focus-on-fill)" in m.group(1)


def test_nav_follows_main_in_the_dom_for_every_page(db_full):
    conn, cfg = db_full
    c = make_client(conn, cfg)
    for path in ("/", "/patient/twin_a", "/patient/twin_b"):
        html = c.get(path, headers=PARENT).text
        assert html.index('class="skip-link"') < html.index('id="main"') < html.index('aria-label="Pages"'), path
        assert html.count('aria-label="Pages"') == 1


def test_sparkline_has_no_x_axis_but_keeps_the_y_axis():
    svg = charts.sparkline([1.0, 3.0, 2.0, 4.0])
    lines = [tuple(map(float, m)) for m in
             re.findall(r'class="axis-line" x1="([\d.]+)" y1="([\d.]+)" x2="([\d.]+)" y2="([\d.]+)"', svg)]
    assert any(x1 == x2 and y2 - y1 > 10 for x1, y1, x2, y2 in lines)  # y axis
    assert not any(y1 == y2 and x2 - x1 > 20 for x1, y1, x2, y2 in lines)  # no long horizontal line
    assert "<polyline" in svg
    assert re.search(r"\.to-top \{[^}]*margin: calc\(-1 \* var\(--space-3\)\)", CSS_CODE)
