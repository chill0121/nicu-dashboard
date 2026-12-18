"""Design round 7: section rule, one-column growth charts, paired-chart cues, no replayed draw."""

import re
from datetime import date
from types import SimpleNamespace

from nicu.web import charts
from tests.web.test_design_r4 import CSS_CODE, WEB
from tests.web.test_design_r6 import rule, twin_series
from tests.web.test_overview_page import PARENT, make_client
from tests.web.test_task6b import db_full  # noqa: F401

JS_EARLY = (WEB / "static/early.js").read_text()


# 1. sections -------------------------------------------------------------------------------
def test_section_rule_is_strong_and_heavier_than_row_hairlines():
    sec = rule(".card, .panel, .section")
    assert "2px solid var(--color-border-strong)" in sec
    assert "var(--space-5) 0 0" in sec  # more air above the heading than round 6 (space-4)
    assert "border-bottom: 1px solid var(--color-border)" in rule(".lab")
    assert "2px solid var(--color-border-strong)" in rule(".tile")


def test_summary_is_a_step_larger_and_marks_differ_by_shape():
    assert re.search(r"--font-size-primary:\s*1\.75rem", CSS_CODE)
    assert "var(--font-size-primary)" in rule(".panel.subj-summary > h2:first-child")
    assert "display: none" in rule(".panel.subj-summary > h2:first-child::before")  # no bullet-like square
    assert "border-bottom: 0.52em solid" in rule(".panel.subj-growth > h2:first-child::before")  # triangle
    assert "rotate(45deg)" in rule(".panel.subj-brady > h2:first-child::before")  # diamond
    assert "border-radius: 50%" in rule(".panel.subj-labs > h2:first-child::before")  # ring


def test_note_derived_notable_event_is_tagged(db_full):  # noqa: F811
    conn, cfg = db_full
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    assert 'Latest notable event <span class="tag">from notes</span>' in html


# 2. growth charts ----------------------------------------------------------------------------
def test_growth_charts_are_one_column_below_1100px():
    assert "grid-template-columns: 1fr" in rule(".charts")
    assert re.search(r"@media \(min-width: 1100px\) \{ \.charts \{ grid-template-columns: repeat\(3,", CSS_CODE)
    assert not re.search(r"@media \(min-width: 720px\) \{ \.charts", CSS_CODE)
    assert "width: 100%" in rule(".charts .chart svg")


def test_line_chart_axis_text_keeps_its_size():
    svg = charts.line_chart([(date(2026, 12, 1), 1200.0), (date(2026, 12, 5), 1300.0)], unit="g")
    assert all(int(s) >= 15 for s in re.findall(r'class="axis"[^>]*font-size="(\d+)"', svg))
    assert 'viewBox="0 0 320 150"' in svg


# 3. paired chart -----------------------------------------------------------------------------
def test_twin_b_line_is_dashed_and_twin_a_solid():
    svg = charts.paired_line_chart(twin_series())
    lines = re.findall(r'<polyline class="pair-line"[^>]*>', svg)
    assert len(lines) == 2
    assert "stroke-dasharray" not in lines[0] and 'stroke-dasharray="8 5"' in lines[1]


def long_series(a, b):
    mk = lambda lab, slot, v: SimpleNamespace(label=lab, slot=slot, points=[(0, 1156.0), (18, v)],
                                              dates=[date(2026, 11, 28)] * 2)
    return [mk(a, 1, 1447.0), mk(b, 2, 1543.0)]


def test_end_labels_wrap_with_full_label_in_title_and_aria():
    svg = charts.paired_line_chart(long_series("Baby Bartholomew Jr", "Baby Alexander Quinn"))
    assert "<tspan" in svg and "…" not in svg
    # the shared "Baby" prefix is dropped from the visible label only when it does not fit
    shown = re.findall(r'<tspan[^>]*>([^<]*)</tspan>', svg)
    assert "Bartholomew" in shown and "Alexander" in shown and "Baby" not in shown
    assert "<title>Baby Bartholomew Jr, latest" in svg and "<title>Baby Alexander Quinn, latest" in svg
    assert "Baby Bartholomew Jr: first" in svg and "Baby Alexander Quinn: first" in svg  # aria-label


def test_shared_prefix_never_collapses_to_identical_labels():
    svg = charts.paired_line_chart(long_series("Ward 7 Cot 12 Smith", "Ward 7 Cot 12 Jones"))
    texts = re.findall(r'<text class="pair-label"[^>]*>(.*?)</text>', svg)
    assert len(set(texts)) == 2 and "Smith" in texts[0] + texts[1] and "Jones" in texts[0] + texts[1]
    # a very long single word is cut, never bleeds: ellipsis, three lines at most
    svg = charts.paired_line_chart(long_series("A" * 60, "B" * 60))
    assert svg.count("…") == 2
    assert all(t.count("<tspan") <= 3 for t in re.findall(r'<text class="pair-label".*?</text>', svg))


def test_multi_line_end_labels_do_not_overlap():
    svg = charts.paired_line_chart(long_series("Baby Bartholomew Jr", "Baby Alexander Quinn"))
    ys = sorted(float(y) for y in re.findall(r'class="pair-label" x="[\d.]+" y="([\d.]+)"', svg))
    assert ys[1] - ys[0] >= 16 * 3  # two label lines plus the value line


def test_pair_reveal_is_css_only_and_skipped_after_reload():
    assert "pair-reveal" in rule(".pair-reveal") or "animation: pair-reveal 400ms" in CSS_CODE
    assert re.search(r"\.no-draw \.draw-line, \.no-draw \.pair-reveal", CSS_CODE)
    assert "<script" not in charts.paired_line_chart(twin_series())


# 4. no replay after a reload ------------------------------------------------------------------
def test_early_script_is_external_and_marks_reloads(db_full):  # noqa: F811
    assert 'type === "reload"' in JS_EARLY and 'classList.add("no-draw")' in JS_EARLY
    assert "nicu-refreshed" in JS_EARLY and "/refresh" in JS_EARLY
    conn, cfg = db_full
    c = make_client(conn, cfg)
    html = c.get("/", headers=PARENT).text
    assert '<script src="/static/early.js"></script>' in html
    assert not re.search(r"<script(?![^>]*\bsrc=)", html)  # no inline script
    assert "default-src 'self'" in c.get("/", headers=PARENT).headers["content-security-policy"]
    assert c.get("/static/early.js", headers=PARENT).status_code == 200


# 5. small nits --------------------------------------------------------------------------------
def test_tile_link_is_44px_with_ring_clear_of_the_bead():
    assert "min-height: 44px" in rule(".tile h2 a")
    assert "outline-offset: 2px" in rule(".tile a:focus-visible")


def test_banner_link_wraps_tightly_and_keeps_44px():
    r = rule(".banner a")
    assert "line-height: 1.3" in r and "min-height: 44px" in r
