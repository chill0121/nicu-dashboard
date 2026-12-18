"""Design round 6: serif numerals, masthead, open sections, paired chart, one tag style."""

import re
from datetime import date
from types import SimpleNamespace

from nicu.web import charts
from tests.web.test_design_r4 import CSS_CODE, WEB
from tests.web.test_overview_page import PARENT, make_client
from tests.web.test_task6b import db_full, empty  # noqa: F401

CSS = (WEB / "static/app.css").read_text()


def rule(selector: str) -> str:
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", CSS_CODE)
    assert m, selector
    return m.group(1)


def twin_series():
    return [
        SimpleNamespace(label="Twin A", slot=1, points=[(0, 1156.0), (7, 1280.0), (14, 1430.0), (18, 1447.0)],
                        dates=[date(2026, 11, 28)] * 4),
        SimpleNamespace(label="Twin B", slot=2, points=[(0, 1190.0), (7, 1330.0), (14, 1480.0), (18, 1543.0)],
                        dates=[date(2026, 11, 28)] * 4),
    ]


# 1. typography ---------------------------------------------------------------------------
def test_system_only_fonts_and_serif_tokens():
    assert "@font-face" not in CSS and "url(" not in CSS
    m = re.search(r"--font-display:\s*([^;]+);", CSS)
    assert m and m.group(1).startswith("ui-serif") and '"New York"' in m.group(1) and "Georgia" in m.group(1)
    assert "system-ui" in re.search(r"--font-stack:\s*([^;]+);", CSS).group(1)
    for tok in ("--font-size-xs", "--font-size-sm", "--font-size-md", "--font-size-lg",
                "--font-size-section", "--font-size-day", "--font-size-page", "--font-size-xl", "--font-size-mast"):
        assert re.search(tok + r":\s*[\d.]+rem", CSS), tok
    assert "tabular-nums" in rule("body")
    for sel in (".mast-day", ".tile-day", ".weight-value"):
        assert "var(--font-display)" in rule(sel), sel
    assert "var(--font-display)" in rule("h1, h2")


# 2. masthead -----------------------------------------------------------------------------
def test_masthead_is_day_counter_without_goal_wording(db_full):  # noqa: F811
    conn, cfg = db_full
    html = make_client(conn, cfg).get("/patient/twin_a", headers=PARENT).text
    head = re.search(r'<section id="header".*?</section>', html, re.DOTALL).group(0)
    assert re.search(r'<p class="mast-day">Day \d+</p>', head)
    assert re.search(r"corrected age \d+ weeks? \d+ days?", head)
    assert '<h1 class="mast-name">' in head
    low = re.sub(r"<[^>]+>", " ", head).lower()
    for word in ("discharge", "goal", "target", "countdown", "until", "remaining", "left", "expected", "going home"):
        assert word not in low, word
    ov = make_client(conn, cfg).get("/", headers=PARENT).text
    assert ov.count('class="tile-day"') == 2


# 3. open sections ------------------------------------------------------------------------
def test_no_left_edge_on_cards_panels_tiles_or_banner():
    for sel in (".card, .panel, .section", ".tile", ".banner", ".followup", ".status-failed"):
        for m in re.finditer(re.escape(sel) + r"\s*\{([^}]*)\}", CSS_CODE):
            assert "border-left" not in m.group(1), sel
    assert "border-left: 4px solid var(--subject" not in CSS_CODE
    assert "border-left: 3px solid" not in CSS_CODE
    assert "border-radius" not in rule(".card, .panel, .section")
    assert "background" not in rule(".card, .panel, .section")


def test_subject_colour_is_only_a_heading_mark_not_a_dot_per_row(db_full):  # noqa: F811
    for gone in (".stat dt::before", ".facts dt::before", ".row > summary::before"):
        assert gone not in CSS_CODE
    assert re.search(r'\.panel\[class\*="subj-"\] > h2:first-child::before', CSS_CODE)
    conn, cfg = db_full
    html = make_client(conn, cfg).get("/patient/twin_a", headers=PARENT).text
    assert 'class="subj-growth"' in html and 'class="subj-labs"' in html  # chips keep the subject colour
    assert "border-bottom: 4px solid var(--subject" in CSS_CODE


# 4. rows ---------------------------------------------------------------------------------
def test_overview_rows_are_not_truncated(db_full):  # noqa: F811
    prev = rule(".row-preview")
    assert "text-overflow" not in prev and "nowrap" not in prev and "overflow-wrap: anywhere" in prev
    assert "ellipsis" not in rule(".row-text") and "text-align: right" not in prev
    conn, cfg = db_full
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    assert '<span class="row-text"><span class="row-label">' in html
    assert "card-head-sub" in html


# 5. paired chart -------------------------------------------------------------------------
def test_paired_chart_both_twins_labels_shapes():
    svg = charts.paired_line_chart(twin_series())
    assert svg.count("<polyline") == 2 and "twin-1" in svg and "twin-2" in svg
    assert 'class="pair-label"' in svg and svg.count('class="pair-label"') == 2
    assert ">Twin A<" in svg and ">Twin B<" in svg and "1,447 g" in svg and "1,543 g" in svg
    assert "<circle" in svg and "<rect" in svg  # A circles, B squares
    assert svg.count('class="axis-line"') >= 6 and "Days since birth" in svg
    assert all(int(s) >= 12 for s in re.findall(r'font-size="(\d+)"', svg))
    assert 'role="img"' in svg and "Twin A: first 1,156 g" in svg and "Twin B: first 1,190 g" in svg
    assert "legend" not in svg.lower() and "<style" not in svg and 'style="' not in svg


def test_paired_chart_labels_never_overlap_and_scale_is_shared():
    close = twin_series()
    close[1].points = [(0, 1156.0), (18, 1450.0)]
    svg = charts.paired_line_chart(close)
    ys = sorted(float(y) for y in re.findall(r'class="pair-label" x="[\d.]+" y="([\d.]+)"', svg))
    assert ys[1] - ys[0] >= 30
    assert charts.paired_scale_start(twin_series()) == 1100.0
    rows = charts.paired_rows(twin_series())
    assert rows[0] == (0, [1156.0, 1190.0]) and len(rows) == 4
    assert "No data" in charts.paired_line_chart([])


def test_overview_has_paired_chart_note_and_table(db_full):  # noqa: F811
    conn, cfg = db_full
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    assert 'class="chart chart-pair"' in html and html.count("pair-line") >= 2
    assert re.search(r"Scale starts at [\d,]+ g, not 0", html)
    assert '<table class="pair-table">' in html and 'scope="col"' in html
    assert "ahead" not in html.lower() and "behind" not in html.lower() and "percentile" not in html.lower()
    # the shared chart does not sit inside any swapped region
    assert "hx-target" not in re.search(r'<section class="section pair".*?</section>', html, re.DOTALL).group(0)


def test_line_draw_only_under_no_preference_and_never_loops():
    m = re.search(r"@media \(prefers-reduced-motion: no-preference\) \{(.*?)\n\}", CSS, re.DOTALL)
    assert m and "line-draw 400ms" in m.group(1) and "stroke-dasharray" in m.group(1)
    outside = CSS.replace(m.group(0), "")
    assert "line-draw" not in outside.replace("@keyframes line-draw", "")
    assert "infinite" not in CSS and "animation-iteration-count" not in CSS
    assert "<script" not in charts.paired_line_chart(twin_series())


# 6. bead and one tag style ----------------------------------------------------------------
def test_nav_uses_beads_not_person_icons(db_full):  # noqa: F811
    conn, cfg = db_full
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    nav = html[html.index('aria-label="Pages"'):]
    assert nav.count("bead-icon") == 2 and "pair-icon" in nav
    assert 'cy="8" r="3.5"' not in nav


def test_one_tag_style():
    for gone in (".stat-tag", ".note-badge", ".followup-chip", ".lab .tag", ".followup .tag", ".tag.new", ".tag.flag"):
        assert gone not in CSS_CODE, gone
    assert len(re.findall(r"^\.tag \{", CSS_CODE, re.MULTILINE)) == 1


def test_palette_contrast_gate_passes():
    import importlib.util

    spec = importlib.util.spec_from_file_location("pc", WEB.parents[2] / "scripts/palette_check.py")
    pc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pc)
    assert pc.verify() == []
