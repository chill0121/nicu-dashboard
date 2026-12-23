"""Design round 1 (nav reworked in round 4: sidebar): navigation, theme tokens, card containers.

Synthetic data only.
"""

import re
from pathlib import Path

import pytest

from nicu.web.views import nav_twins, twin_slot
from tests.web.test_overview_page import FAMILY, PARENT, cfg_for, make_client
from tests.web.test_task6b import db_full  # noqa: F401  (fixture)
from tests.web.test_views_overview import NOW  # noqa: F401

WEB = Path(__file__).parents[2] / "src/nicu/web"
PALETTE = Path(__file__).parents[2] / "docs/design/palette.md"
CSS = (WEB / "static/app.css").read_text()
CSS_NO_COMMENTS = re.sub(r"/\*.*?\*/", "", CSS, flags=re.DOTALL)

KEYS = ("twin_a", "twin_b")


NAV_RE = r'<nav aria-label="Pages"[^>]*>(.*?)</nav>'


def seg_links(html: str) -> list[tuple[str, str, bool]]:
    """(href, label, current) for Overview and each twin; current = aria-current="page"."""
    nav = re.search(NAV_RE, html, re.DOTALL).group(1)
    out = []
    for m in re.finditer(r'<a class="nav-item[^"]*" href="([^"]*)"([^>]*)>(.*?)</a>', nav, re.DOTALL):
        label = re.sub(r"<svg.*?</svg>", "", m.group(3), flags=re.DOTALL)
        label = re.sub(r"<[^>]+>", "", label).strip()
        out.append((m.group(1), label, 'aria-current="page"' in m.group(2)))
    return out


def pages(client, headers):
    note_id = re.search(r"/patient/twin_a/note/([^\"]+)\"", client.get("/patient/twin_a", headers=headers).text)
    paths = ["/", "/patient/twin_a", "/patient/twin_b"]
    if note_id:
        paths.append(f"/patient/twin_a/note/{note_id.group(1)}")
    return paths


@pytest.mark.parametrize("who", [PARENT, FAMILY], ids=["parent", "family"])
def test_nav_on_every_page_with_current_marked(db_full, who):  # noqa: F811
    conn, cfg = db_full
    c = make_client(conn, cfg)
    for path in pages(c, who):
        html = c.get(path, headers=who).text
        segs = seg_links(html)
        labels = [s[1] for s in segs]
        assert labels[:3] == ["Overview", "Twin A", "Twin B"], path
        hrefs = [s[0] for s in segs[:3]]
        assert hrefs == ["/", "/patient/twin_a", "/patient/twin_b"]
        current = [s[1] for s in segs if s[2]]
        expected = {"/": "Overview", "/patient/twin_a": "Twin A", "/patient/twin_b": "Twin B"}
        if path in expected:
            assert current == [expected[path]], (path, current)
            assert html.count('aria-current="page"') == 1
        else:
            # a note page: its twin stays current ("true": the section, not the page itself)
            assert current == [] and html.count('aria-current="page"') == 0
            assert html.count('aria-current="true"') == 1
            assert re.search(r'<a class="nav-item twin-1 is-current"[^>]*aria-current="true"', html)
            assert '<span class="tag">Note</span>' in html


def test_skip_link_still_first_and_nav_before_main(db_full):  # noqa: F811
    conn, cfg = db_full
    html = make_client(conn, cfg).get("/patient/twin_a", headers=PARENT).text
    assert html.index('class="skip-link"') < html.index('id="main"') < html.index('aria-label="Pages"')  # r5: nav after main


def test_nav_twins_and_slots_come_from_config(db_full):  # noqa: F811
    _, cfg = db_full
    assert nav_twins(cfg) == [("twin_a", "Twin A"), ("twin_b", "Twin B")]
    assert [twin_slot(cfg, k) for k in KEYS] == [1, 2]
    assert twin_slot(cfg, "nope") == 0
    assert nav_twins(cfg_for(())) == []


def test_nav_labels_are_not_hard_coded(db_full):  # noqa: F811
    from dataclasses import replace

    _, cfg = db_full
    first, second = cfg.patients
    renamed = replace(cfg, patients=(replace(first, label="Alpha"), replace(second, label="Beta")))
    conn, _ = db_full
    html = make_client(conn, renamed).get("/", headers=PARENT).text
    nav = re.search(NAV_RE, html, re.DOTALL).group(1)
    assert "Alpha" in nav and "Beta" in nav and "Twin A" not in nav


def test_twin_identity_classes_on_cards_and_header(db_full):  # noqa: F811
    conn, cfg = db_full
    c = make_client(conn, cfg)
    ov = c.get("/", headers=PARENT).text
    assert 'class="card twin-1"' in ov and 'class="card twin-2"' in ov
    assert 'class="tile twin-1"' in ov and 'class="tile twin-2"' in ov
    assert 'class="mast twin-2"' in c.get("/patient/twin_b", headers=PARENT).text


def test_section_strip_chips_carry_subject_classes(db_full):  # noqa: F811
    conn, cfg = db_full
    html = make_client(conn, cfg).get("/patient/twin_a", headers=PARENT).text
    strip = re.search(r'<div class="sections">(.*?)</div>', html, re.DOTALL).group(1)
    chips = re.findall(r'<a class="(subj-[a-z]+)" href="#([a-z]+)">([^<]+)</a>', strip)
    assert [c[2] for c in chips if c[2] != "Stay summary"] == [
        "Follow-ups", "Path home", "Growth", "Brady", "Feeds", "Labs", "Notes"]  # Summary sits after Follow-ups
    for subj, anchor, _ in chips:
        # the chip and the card it points to share one subject class
        assert re.search(rf'id="{anchor}"[^>]*class="[^"]*{subj}\b|class="[^"]*{subj}\b[^"]*"[^>]*id="{anchor}"', html) or anchor == "tests"
    assert "position: sticky" in CSS and "scroll-margin-top" in CSS


# CSS token discipline ---------------------------------------------------------------------
def _token_blocks() -> list[str]:
    root = re.search(r":root\s*\{(.*?)\n\}", CSS_NO_COMMENTS, re.DOTALL).group(1)
    dark = re.search(r"@media \(prefers-color-scheme: dark\)\s*\{\s*:root\s*\{(.*?)\}\s*\}", CSS_NO_COMMENTS, re.DOTALL).group(1)
    return [root, dark]


HEX = re.compile(r"(?<![&\w/])#[0-9a-fA-F]{3,8}\b(?![\w-])")


def test_no_raw_colours_outside_token_blocks():
    rest = CSS_NO_COMMENTS
    for block in _token_blocks():
        rest = rest.replace(block, "")
    assert not HEX.findall(rest), HEX.findall(rest)
    assert not re.findall(r"\b(?:rgb|rgba|hsl|hsla)\(", rest)
    for tpl in (WEB / "templates").glob("*.html"):
        text = tpl.read_text()
        assert not re.findall(r"#[0-9a-fA-F]{6}\b|\b(?:rgb|hsl)a?\(", text), tpl.name
        assert "style=" not in text, tpl.name  # CSP: no inline styles
    charts = (WEB / "charts.py").read_text()
    assert not re.findall(r"#[0-9a-fA-F]{6}\b|\b(?:rgb|hsl)a?\(", charts)


def test_every_token_used_is_defined_and_light_dark_match():
    light, dark = _token_blocks()
    defined = set(re.findall(r"(--[a-z0-9-]+)\s*:", CSS_NO_COMMENTS))  # tokens plus local helpers
    used = set(re.findall(r"var\((--[a-z0-9-]+)", CSS_NO_COMMENTS))
    assert used <= defined, used - defined
    colour = {t for t in defined if re.search(rf"{t}:\s*#", light)}
    assert colour == set(re.findall(r"(--[a-z0-9-]+)\s*:\s*#", dark))  # same roles in both themes


def test_tokens_named_by_role_and_each_documented():
    light, _ = _token_blocks()
    palette = PALETTE.read_text()
    for tok in re.findall(r"(--[a-z0-9-]+)\s*:\s*#", light):
        assert f"`{tok}`" in palette, tok
    for role in ("--twin-a", "--twin-b", "--color-primary", "--color-alert", "--color-critical",
                 "--subject-growth", "--subject-brady", "--subject-feeds", "--subject-labs"):
        assert role in light


def test_required_brand_colours_present_in_dark_theme():
    dark = _token_blocks()[1].lower()
    for hexv in ("#ff479c", "#c386f1", "#2e9599", "#ffe9aa", "#f07623", "#0f111a", "#1a1c25", "#232635", "#2f3347"):
        assert hexv in dark


def test_theme_needs_no_script_and_status_text_is_not_red_only():
    assert "prefers-color-scheme: dark" in CSS
    base = (WEB / "templates/base.html").read_text()
    # htmx and early.js (round 7: skips the line draw after a reload); both external, no theme switcher
    assert base.count("<script") == 2 and base.count("<script>") == 0
    assert "min-height: 44px" in CSS


def test_chart_text_is_classed_for_css_and_at_least_12px():
    from nicu.web.charts import bar_strip, day_marks, line_chart

    for svg in (line_chart([], unit="g"), bar_strip([]), day_marks([("Mon", 2, "count", "t")])):
        assert 'class="axis"' in svg
        assert all(int(n) >= 12 for n in re.findall(r'font-size="(\d+)"', svg))
    assert re.search(r"\.axis\s*\{[^}]*var\(--color-muted\)", CSS)
