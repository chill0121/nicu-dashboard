# ruff: noqa: F811
"""Names round: the "Stay summary" heading, coloured weight-change arrows, real labels everywhere,
and the fixed bottom bar staying put on the detail pages (no page wider than the phone)."""

import re
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from jinja2 import Environment, FileSystemLoader, select_autoescape

from nicu.web import views
from nicu.web.views import build_overview
from tests.web.test_design_r4 import CSS_CODE
from tests.web.test_design_r6 import db_full  # noqa: F401
from tests.web.test_overview_page import NOW, PARENT, cfg_for, db, make_client  # noqa: F401

WEB = Path(views.__file__).parent
TEMPLATES = WEB / "templates"
SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def _rule(selector: str) -> str:
    return "".join(re.findall(r"(?m)^" + re.escape(selector) + r" \{([^}]*)\}", CSS_CODE))


def _env() -> Environment:
    return Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html"]))


# (1) Stay summary ------------------------------------------------------------------------
def test_summary_heading_and_chip_say_stay_summary(db_full):
    conn, cfg = db_full
    html = make_client(conn, cfg).get("/patient/twin_a", headers=PARENT).text
    assert re.search(r'<h2 id="h-summary">Stay summary</h2>', html)
    assert re.search(r'<a class="subj-summary" href="#summary">Stay summary</a>', html)
    assert "Summary of the stay so far" not in html
    for f in TEMPLATES.glob("*.html"):
        assert "of the stay so far" not in f.read_text(), f.name


def test_summary_heading_is_short_enough_for_one_line_at_320():
    # 28 px serif at 12 characters is about 190 px of the 288 px column (checked in Chrome).
    text = re.search(r'<h2 id="h-summary">([^<]+)</h2>', (TEMPLATES / "_summary.html").read_text()).group(1)
    assert len(text) <= 14
    assert "white-space" not in _rule(".panel > h2:first-child") or "nowrap" not in _rule(".panel > h2:first-child")


# (2) Coloured weight-change arrows ---------------------------------------------------------
def _card(direction, text, words):
    return SimpleNamespace(weight_delta_dir=direction, weight_delta_text=text, weight_delta_words=words)


def _delta_html(card) -> str:
    return _env().from_string('{% import "_macros.html" as m %}{{ m.delta(c) }}').render(c=card)


def test_weight_delta_direction_for_each_sign():
    g = lambda change: SimpleNamespace(latest=object(), change_g=change)
    assert views._weight_delta(g(20.0)) == ("20 g", "up 20 g since the last weight", "up")
    assert views._weight_delta(g(-15.4)) == ("15 g", "down 15 g since the last weight", "down")
    assert views._weight_delta(g(0.2)) == ("no change", "no change since the last weight", "flat")
    assert views._weight_delta(g(None)) == ("", "", "")
    assert views._weight_delta(SimpleNamespace(latest=None, change_g=3.0)) == ("", "", "")


def test_delta_macro_up_down_flat_and_empty():
    up = _delta_html(_card("up", "20 g", "up 20 g since the last weight"))
    assert 'class="delta delta-up"' in up and "<svg" in up and 'aria-hidden="true"' in up
    assert '<span class="sr-only">up 20 g since the last weight</span>' in up
    assert ">20 g<" in up
    down = _delta_html(_card("down", "15 g", "down 15 g since the last weight"))
    assert 'class="delta delta-down"' in down and "down 15 g since the last weight" in down
    assert up.count("<path") == 1 and down.count("<path") == 1
    assert re.search(r'<path d="([^"]+)"', up).group(1) != re.search(r'<path d="([^"]+)"', down).group(1)  # shapes differ
    flat = _delta_html(_card("flat", "no change", "no change since the last weight"))
    assert 'class="delta delta-flat"' in flat and "no change since the last weight" in flat
    assert _delta_html(_card("", "", "")).strip() == ""


def test_delta_arrow_is_decoration_and_words_reach_screen_readers():
    for d, words in (("up", "up 8 g since the last weight"), ("down", "down 8 g since the last weight")):
        h = _delta_html(_card(d, "8 g", words))
        assert re.search(r'<svg[^>]*aria-hidden="true"[^>]*focusable="false"', h)
        assert re.search(r'<span aria-hidden="true">8 g</span>', h)  # the visible number is not read twice
        assert words in re.sub(r"<[^>]+>", "", h)


def test_overview_and_detail_use_the_same_delta_component(db_full):
    conn, cfg = db_full
    client = make_client(conn, cfg)
    ov = client.get("/", headers=PARENT).text
    cards = build_overview(conn, cfg, NOW).cards
    for c in cards:
        if c.weight_delta_dir in ("up", "down"):
            assert f'class="delta delta-{c.weight_delta_dir}"' in ov
            assert c.weight_delta_words in ov
            detail = client.get(f"/patient/{c.key}", headers=PARENT).text
            keyfacts = re.search(r'<section id="keyfacts".*?</section>', detail, re.DOTALL).group(0)
            assert f'class="delta delta-{c.weight_delta_dir}"' in keyfacts and c.weight_delta_words in keyfacts
    assert any(c.weight_delta_dir in ("up", "down") for c in cards)
    assert "▲" not in ov and "▼" not in ov  # the text glyphs are replaced by the shapes


def test_delta_tokens_exist_in_both_themes_and_are_used_only_through_roles():
    css = re.sub(r"/\*.*?\*/", "", CSS_CODE, flags=re.DOTALL)
    root = re.search(r":root\s*\{(.*?)\n\}", css, re.DOTALL).group(1)
    dark = re.search(r"@media \(prefers-color-scheme: dark\)\s*\{\s*:root\s*\{(.*?)\}\s*\}", css, re.DOTALL).group(1)
    for block in (root, dark):
        assert re.search(r"--delta-up:\s*#[0-9a-f]{6}", block) and re.search(r"--delta-down:\s*#[0-9a-f]{6}", block)
    assert "color: var(--delta-up)" in _rule(".delta-up")
    assert "color: var(--delta-down)" in _rule(".delta-down")
    assert "var(--color-muted)" in _rule(".delta-flat")
    assert "currentColor" in _rule(".delta svg") or "fill: currentColor" in _rule(".delta svg")


def test_delta_tokens_pass_the_palette_gate_and_are_documented():
    import importlib.util

    spec = importlib.util.spec_from_file_location("pc", SCRIPTS / "palette_check.py")
    pc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pc)
    assert {"delta-up", "delta-down"} <= set(pc.TEXT_ON_SURFACES) and {"delta-up", "delta-down"} <= set(pc.MEANINGS)
    assert pc.verify() == []
    light, dark = pc.blocks()
    for t in (light, dark):
        for k in ("delta-up", "delta-down"):
            for ground in ("color-bg", "color-surface", "color-raised"):
                assert pc.ratio(t[k], t[ground]) >= 4.5, (k, ground)
    doc = (WEB.parents[2] / "docs/design/palette.md").read_text()
    assert "--delta-up" in doc and "--delta-down" in doc and "supersedes" in doc


# (3) Real labels from the config, short and long, everywhere -------------------------------
def _with_labels(cfg, *labels):
    pats = tuple(replace(p, label=lab) for p, lab in zip(cfg.patients, labels, strict=True))
    return replace(cfg, patients=pats)


def test_no_template_or_view_hardcodes_a_twin_name():
    for f in list(TEMPLATES.glob("*.html")) + list(WEB.glob("*.py")):
        assert not re.search(r"Twin [AB]\b", f.read_text()), f.name


def test_short_and_long_labels_render_everywhere(db_full):
    conn, cfg0 = db_full
    for labels in (("Quill", "Brook"), ("Quill Longname-Extraordinary Synthetic", "Brook Longname-Extraordinary Synthetic")):
        cfg = _with_labels(cfg0, *labels)
        client = make_client(conn, cfg)
        ov = client.get("/", headers=PARENT).text
        for key, lab in zip((p.key for p in cfg.patients), labels, strict=True):
            detail = client.get(f"/patient/{key}", headers=PARENT).text
            for html in (ov, detail):
                assert f'aria-label="{lab}' in html and f'title="{lab}"' in html  # nav item, full text
                assert f'<span class="nav-label">{lab}</span>' in html
            assert f"{lab}<span class=\"tile-go\"" in ov  # tile heading
            assert re.search(rf'<h1 class="mast-name">.*{re.escape(lab)}</h1>', detail)
            assert f"<title>{lab} " in detail
        # chart end labels and the chart's text alternative carry the labels (end labels wrap, never overflow)
        assert all(lab in ov for lab in labels[:1]) and "pair-label" in ov
        assert "Synthetic Twin" not in ov and "Twin A" not in ov and "Twin B" not in ov


def test_nav_label_and_tile_names_can_wrap_instead_of_overflowing():
    assert "overflow-wrap: anywhere" in _rule(".nav-label") and "line-clamp: 2" in _rule(".nav-label")
    assert "overflow-wrap: anywhere" in _rule(".tile h2 a")
    assert "min-width: 0" in _rule(".side-list li")


# (4) The bottom bar and the page width -----------------------------------------------------
def test_headings_with_a_tag_may_wrap_so_the_page_is_never_wider_than_the_phone():
    # Root cause: .panel > h2 is a flex row and .tag is nowrap, so "Bradycardia tracker" plus the
    # "from notes, may be incomplete" tag (real data) was 331 px wide and widened the whole page
    # past a 320 to 360 px phone (the layout viewport grows, fixed elements go with it).
    for sel in (".panel > h2:first-child", ".card-head h2", ".section > h2"):
        decl = re.search(r"(?m)^[^\n{]*" + re.escape(sel) + r"[^\n{]*\{([^}]*)\}", CSS_CODE).group(1)
        assert "display: flex" in decl and "flex-wrap: wrap" in decl, sel
    assert "white-space: normal" in _rule(".panel > h2 .tag, .card-head h2 .tag")  # a tag in a heading wraps


def test_page_cannot_scroll_sideways_and_nav_has_its_own_layer():
    page = _rule("html") + _rule("body")
    assert "overflow-x: clip" in _rule("html") and "overflow-x: clip" in _rule("body"), page
    nav = _rule(".sidenav")
    assert "position: fixed" in nav and "transform: translateZ(0)" in nav
    assert "min-width: 0" in _rule(".content") and "min-width: 0" in _rule(".shell")
    assert "min-width: 0" in _rule(".sections") or "min-width: 0" in _rule(".jump")
    # nothing between the viewport and the nav that would trap position: fixed
    for sel in ("body", ".shell", ".content", "main"):
        assert not re.search(r"(?<![-\w])(transform|filter|perspective|contain|will-change|backdrop-filter):", _rule(sel)), sel


def test_nav_is_a_direct_child_of_the_shell_on_every_page(db_full):
    conn, cfg = db_full
    client = make_client(conn, cfg)
    for path in ("/", "/patient/twin_a", "/patient/twin_b"):
        html = client.get(path, headers=PARENT).text
        assert re.search(r'</div>\s*<nav aria-label="Pages" class="sidenav">', html), path
