# ruff: noqa: F811
"""Design round 4: sidebar and tab bar (no powerline), IDFS history strip, no explain fold,
axis lines on every line chart, full visitor list. Synthetic data only."""

import re
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from nicu.web import charts
from nicu.web.views import build_detail, build_overview
from tests.web.test_design_r1 import NAV_RE, pages
from tests.web.test_overview_page import FAMILY, PARENT, make_client
from tests.web.test_task6b import db_full, empty  # noqa: F401
from tests.web.test_views_overview import NOW

ROOT = Path(__file__).parents[2]
WEB = ROOT / "src/nicu/web"
CSS = (WEB / "static/app.css").read_text()
CSS_CODE = re.sub(r"/\*.*?\*/", "", CSS, flags=re.DOTALL)


def nav(html: str) -> str:
    return re.search(NAV_RE, html, re.DOTALL).group(1)


# 1. sidebar and bottom bar --------------------------------------------------------------------
def test_no_powerline_chevrons_in_templates_or_css():
    # round 7: the paired line reveal is the one use of clip-path (an animation, not a shape)
    no_reveal = re.sub(r"@keyframes pair-reveal \{.*?\}\s*\}", "", CSS_CODE, flags=re.DOTALL)
    assert "clip-path" not in no_reveal and "polygon(" not in CSS_CODE
    for pattern in (r"\.crumb", r"\.switch\b", r"\.home\b", r"\.tw\b", r"\.topbar", r"\.seg\b", "chevron", "powerline"):
        assert not re.search(pattern, CSS_CODE, re.IGNORECASE), pattern
    for f in (WEB / "templates").glob("*.html"):
        text = f.read_text()
        for word in ("clip-path", "powerline", "chevron", "crumb", "topbar", 'class="switch"'):
            assert word not in text, (f.name, word)


@pytest.mark.parametrize("who", [PARENT, FAMILY], ids=["parent", "family"])
def test_sidebar_on_every_page_for_every_role(db_full, who):
    conn, cfg = db_full
    c = make_client(conn, cfg)
    for path in pages(c, who):
        html = c.get(path, headers=who).text
        assert html.count('aria-label="Pages"') == 1, path
        assert html.index('class="skip-link"') < html.index('id="main"') < html.index('aria-label="Pages"')  # r5: nav after main
        n = nav(html)
        assert re.findall(r'<a class="nav-item[^"]*" href="([^"]*)"', n) == ["/", "/patient/twin_a", "/patient/twin_b"]
        page_marks = re.findall(r'<a class="nav-item[^"]*" href="([^"]*)"[^>]*aria-current="page"', n)
        if path == "/":
            assert page_marks == ["/"]
        elif "/note/" in path:
            assert page_marks == []  # the twin stays current ("true") and the header says Note
            assert 'href="/patient/twin_a"' in re.search(r'<a [^>]*aria-current="true"[^>]*>', n).group(0)
            assert '<span class="tag">Note</span>' in html
        else:
            assert page_marks == [path]
    # Refresh stays parent-only
    html = c.get("/", headers=who).text
    assert ('action="/refresh"' in html) == (who is PARENT)


def test_bottom_bar_is_the_same_nav_and_css_toggles_the_layout(db_full):
    conn, cfg = db_full
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    assert 'class="sidenav"' in html  # one landmark: bottom bar by default, sidebar from 720 px
    base = re.search(r"\.sidenav \{([^}]*)\}", CSS_CODE).group(1)
    assert "position: fixed" in base and "bottom: 0" in base and "env(safe-area-inset-bottom)" in base
    assert re.search(r"\.side-list \{[^}]*grid-auto-columns: minmax\(0, 1fr\)", CSS_CODE)
    media = re.search(r"@media \(min-width: 720px\) \{\s*\.sidenav \{([^}]*)\}", CSS_CODE).group(1)
    assert "top: 0" in media and "width: calc(var(--side-w)" in media and "border-top: 0" in media
    # tap targets: tab bar item 56 px, sidebar item 48 px (both at least 44)
    assert "--tab-h: 64px" in CSS_CODE and re.search(r"\.nav-item \{[^}]*min-height: var\(--tab-h\)", CSS_CODE)
    # nothing hidden behind the fixed bar
    assert re.search(r"\.content \{[^}]*padding: 0 env\(safe-area-inset-right\) calc\(var\(--tab-h\)", CSS_CODE)
    assert "scroll-padding-bottom: calc(var(--tab-h)" in CSS_CODE
    assert re.search(r"\.content \{ margin-left: calc\(var\(--side-w\)", CSS_CODE)  # wide: room for the sidebar


def test_current_item_has_non_colour_cues_and_long_labels_ellipsis(db_full):
    conn, cfg = db_full
    first, second = cfg.patients
    long = "Twin A with a very long display label"
    c = make_client(conn, replace(cfg, patients=(replace(first, label=long), second)))
    n = nav(c.get("/patient/twin_a", headers=PARENT).text)
    assert f'title="{long}" aria-label="{long} (current)"' in n
    assert 'aria-label="Twin B"' in n and n.count('class="icon check"') == 1
    assert re.search(r"\.nav-item\.is-current[^{]*\{[^}]*font-weight: 800", CSS_CODE)
    assert re.search(r"\.nav-item\.is-current \.nav-label \{[^}]*text-decoration: underline", CSS_CODE)
    assert re.search(r"\.nav-label \{[^}]*-webkit-line-clamp: 2", CSS_CODE)
    assert re.search(r"a\.nav-item:focus-visible", CSS_CODE)


def test_nav_labels_come_from_config_not_templates(db_full):
    conn, cfg = db_full
    first, second = cfg.patients
    renamed = replace(cfg, patients=(replace(first, label="Alpha"), replace(second, label="Beta")))
    c = make_client(conn, renamed)
    for path in ("/", "/patient/twin_b"):
        n = nav(c.get(path, headers=PARENT).text)
        assert "Alpha" in n and "Beta" in n and "Twin A" not in n and "Twin B" not in n
    for f in (WEB / "templates").glob("*.html"):
        assert "Twin A" not in f.read_text() and "Twin B" not in f.read_text(), f.name


def test_section_strip_sticks_to_the_top_of_the_content_and_scroll_margins_follow(db_full):
    assert re.search(r"\.sections \{[^}]*position: sticky; top: var\(--top-sticky\)", CSS_CODE)
    assert "--top-sticky: env(safe-area-inset-top)" in CSS_CODE
    assert "--stick-total: calc(var(--top-sticky) + var(--strip-h))" in CSS_CODE
    assert "bar-sticky" not in CSS_CODE and "--bar-h" not in CSS_CODE
    assert "scroll-padding-top: calc(var(--stick-total)" in CSS_CODE
    # r5: the html scroll-padding-top is the only offset; a scroll-margin-top would add to it
    assert "scroll-margin-top" not in CSS_CODE


# 2. IDFS history ------------------------------------------------------------------------------
def _scores(conn, rows, key="twin_a"):
    for i, (r, q) in enumerate(rows):
        conn.execute(
            "INSERT INTO idfs_scores (patient_key, doc_id, at, readiness, quality) VALUES (?,?,?,?,?)",
            (key, f"s{i}", f"2031-03-{20 + i}T18:00:00+00:00", r, q),
        )
    conn.commit()


def _idfs_html(conn, cfg, path):
    html = make_client(conn, cfg).get(path, headers=PARENT).text
    return html, re.search(r'<div class="idfs subj-feeds">(.*?)</div>\s*(?:</dd>|</div>)', html, re.DOTALL)


def test_idfs_strip_shows_latest_and_five_earlier(empty):
    conn, cfg = empty
    _scores(conn, [(1, 1), (2, 2), (3, 3), (4, 4), (5, 1), (2, 3), (3, 2), (1, 4)])  # 8 entries
    vm = build_detail(conn, cfg, "twin_a", NOW)
    hist = vm.feeding.idfs_history
    assert [(p.readiness, p.quality) for p in hist] == [(3, 3), (4, 4), (5, 1), (2, 3), (3, 2), (1, 4)]
    assert hist[-1].day_text == "Mar 27"  # latest last
    assert build_overview(conn, cfg, NOW).cards[0].idfs_history == hist
    for path in ("/patient/twin_a", "/"):
        html, m = _idfs_html(conn, cfg, path)
        block = m.group(1)
        assert "readiness 1, quality 4" in block  # latest spelled out
        assert "Last 6 scores, oldest to latest" in block
        rows = re.findall(r"<figure class=\"idfs-row\">(.*?)</figure>", block, re.DOTALL)
        assert len(rows) == 2
        for row in rows:
            assert row.count('class="idfs-dot') == 6
            assert row.count("is-latest") == 1 and row.count(">Latest</text>") == 1
            assert row.count("<title>") == 6  # every point has a text alternative
            assert 'role="img"' in row and "oldest to latest:" in row
        assert "Readiness, oldest to latest: 3 on Mar 22" in rows[0]
        assert "Mar 20" not in block and "Mar 21" not in block  # only six are shown
        assert "from note" in html  # the source tag stays


def test_idfs_strip_with_fewer_than_six_and_with_one(empty):
    conn, cfg = empty
    _scores(conn, [(1, 2), (3, 4), (2, 1)])
    _, m = _idfs_html(conn, cfg, "/patient/twin_a")
    assert m.group(1).count('class="idfs-dot') == 6  # 3 per row, two rows
    assert "Last 3 scores" in m.group(1)
    conn.execute("DELETE FROM idfs_scores WHERE doc_id IN ('s0','s1')")
    conn.commit()
    _, m = _idfs_html(conn, cfg, "/patient/twin_a")
    assert "Last 1" not in m.group(1) and "readiness 2, quality 1" in m.group(1)
    assert m.group(1).count("is-latest") == 2


def test_idfs_none_means_no_strip_and_not_stated(empty):
    conn, cfg = empty
    conn.execute(
        "INSERT INTO intakes (patient_key, doc_id, at, total_ml, ml_per_kg, quote)"
        " VALUES ('twin_a','d1','2031-03-31T18:00:00+00:00',300,200,'q')"
    )
    conn.commit()
    html = make_client(conn, cfg).get("/patient/twin_a", headers=PARENT).text
    assert 'class="idfs' not in html and "idfs-dot" not in html
    assert "<dt>IDFS</dt><dd>not stated</dd>" in html
    assert build_detail(conn, cfg, "twin_a", NOW).feeding.idfs_history == []


def test_idfs_with_only_one_part_marks_the_missing_part_and_future_scores_stay_out(empty):
    conn, cfg = empty
    _scores(conn, [(2, None), (3, 1)])
    conn.execute(
        "INSERT INTO idfs_scores (patient_key, doc_id, at, readiness, quality)"
        " VALUES ('twin_a','future','2099-01-01T00:00:00+00:00',5,4)"
    )
    conn.commit()
    hist = build_detail(conn, cfg, "twin_a", NOW).feeding.idfs_history
    assert [(p.readiness, p.quality) for p in hist] == [(2, None), (3, 1)]
    svg = charts.idfs_strip([None, 1], ["Mar 20", "Mar 21"], name="Quality", times=["6 PM", "6 PM"])
    assert "not stated on Mar 20 6 PM" in svg and ">?</text>" in svg and "stroke-dasharray" in svg


def test_idfs_strip_text_is_at_least_12px_and_escaped():
    svg = charts.idfs_strip([1, 2, 3], ["Mar 1", "Mar 2", "<b>x</b>"], name="Quality")
    assert "<b>" not in svg and "&lt;b&gt;" in svg
    assert all(int(s) >= 12 for s in re.findall(r'font-size="(\d+)"', svg))
    width = int(re.search(r'viewBox="0 0 (\d+) ', svg).group(1))
    assert width <= 6 * 48  # six points fit a phone card without scaling the text below 12 px


# 3. explain fold ------------------------------------------------------------------------------
def test_idfs_explain_fold_is_gone_and_the_brady_legend_stays(db_full):
    assert not (WEB / "templates/_idfs_explain.html").exists()
    for f in (WEB / "templates").glob("*.html"):
        assert "_idfs_explain" not in f.read_text() and "what is this" not in f.read_text().lower(), f.name
    conn, cfg = db_full
    c = make_client(conn, cfg)
    for path in ("/", "/patient/twin_a"):
        html = c.get(path, headers=PARENT).text
        assert "what is this" not in html.lower() and "not simply better" not in html
        assert "How to read this" in html  # the brady legend carries meaning and stays


# 4. axis lines --------------------------------------------------------------------------------
def test_line_chart_has_axis_lines_ticks_and_readable_text():
    pts = [(date(2031, 3, d), 1400.0 + d * 7) for d in range(1, 8)]
    svg = charts.line_chart(pts, unit="g")
    lines = re.findall(r'<line class="axis-line" x1="([\d.]+)" y1="([\d.]+)" x2="([\d.]+)" y2="([\d.]+)"/>', svg)
    assert len(lines) >= 2 + 2 + len(pts)  # y axis, x axis, y ticks, one x tick per point
    verticals = [ln for ln in lines if ln[0] == ln[2] and float(ln[3]) - float(ln[1]) > 50]
    horizontals = [ln for ln in lines if ln[1] == ln[3] and float(ln[2]) - float(ln[0]) > 100]
    assert verticals and horizontals
    # data sits clear of the axes: no dot on an axis line
    axis_x, axis_y = float(verticals[0][0]), float(horizontals[0][1])
    for cx, cy in re.findall(r'<circle cx="([\d.]+)" cy="([\d.]+)"', svg):
        assert float(cx) > axis_x + 4 and float(cy) < axis_y - 4
    assert all(int(s) >= 12 for s in re.findall(r'font-size="(\d+)"', svg))
    one = charts.line_chart([(date(2031, 3, 1), 5.0)], unit="cm")  # one point still has axes
    assert one.count('class="axis-line"') >= 2 + 2
    assert 'class="axis-line"' not in charts.line_chart([], unit="g")  # no data, no axes


def test_sparkline_has_axis_lines():
    svg = charts.sparkline([1.0, 3.0, 2.0, 4.0])
    # r5: y axis and its ticks only; a 28 px trend line has no room for a labelled x axis
    assert svg.count('class="axis-line"') >= 1 + 2
    assert charts.sparkline([]) == ""


def test_axis_lines_are_tokens_not_raw_colours_and_on_every_chart_of_the_page(db_full):
    assert re.search(r"\.axis-line \{[^}]*stroke: var\(--color-muted\)", CSS_CODE)
    assert "stroke=\"#" not in (WEB / "charts.py").read_text()
    conn, cfg = db_full
    html = make_client(conn, cfg).get("/patient/twin_a", headers=PARENT).text
    figures = re.findall(r'<figure class="chart">(.*?)</figure>', html, re.DOTALL)
    assert len(figures) == 3  # weight, length, head
    for fig in figures:
        assert fig.count('class="axis-line"') >= 4, fig[:80]
    for spark in re.findall(r'<div class="(?:spark|lab-spark)">(<svg.*?</svg>)', html, re.DOTALL):
        assert 'class="axis-line"' in spark


# 5. who visited -------------------------------------------------------------------------------
ROLES = ["nurse", "dietitian", "lactation", "music_therapy", "physician", "speech_therapy", "social_work"]


def test_who_visited_lists_every_entry(empty):
    conn, cfg = empty
    for i, role in enumerate(ROLES):  # 7 > the old limit of 3
        conn.execute(
            "INSERT INTO visits (patient_key, doc_id, at, role) VALUES ('twin_a',?,?,?)",
            (f"v{i}", f"2031-03-{20 + i}T10:00:00+00:00", role),
        )
    conn.commit()
    card = build_overview(conn, cfg, NOW).cards[0]
    assert len(card.visits) == len(ROLES)
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    row = html.split('<span class="row-label">Who visited</span>')[1].split("</details>")[0]
    assert f"{len(ROLES)} recent" in row
    assert row.count("<li>") == len(ROLES)
    assert "Show all" not in html and "visits[" not in (WEB / "templates/_card.html").read_text()
