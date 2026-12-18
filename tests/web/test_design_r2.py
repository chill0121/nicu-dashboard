# ruff: noqa: F811
"""Design round 2: sticky nav, separate switcher, dashboard tiles, one-line status, detail order.

Synthetic data only.
"""

import re
import sys
import threading
from pathlib import Path

import pytest

from tests.web.test_design_r1 import NAV_RE, pages
from tests.web.test_overview_page import FAMILY, PARENT, cfg_for, make_client
from tests.web.test_refresh import (
    Fake,
    db,  # noqa: F401
    make,
)
from tests.web.test_task6b import _fail, db_full, empty  # noqa: F401
from tests.web.test_views_overview import NOW  # noqa: F401

ROOT = Path(__file__).parents[2]
CSS = (ROOT / "src/nicu/web/static/app.css").read_text()


def nav(html: str) -> str:
    return re.search(NAV_RE, html, re.DOTALL).group(1)


def status_block(html: str) -> str:
    return re.search(r'<section id="status".*?</section>', html, re.DOTALL).group(0)


# 1. navigation (round 4: sidebar and bottom bar replaced the top bar) ---------------------
@pytest.mark.parametrize("who", [PARENT, FAMILY], ids=["parent", "family"])
def test_sidenav_is_on_every_page_and_fixed_at_all_widths(db_full, who):
    conn, cfg = db_full
    c = make_client(conn, cfg)
    for path in pages(c, who):
        html = c.get(path, headers=who).text
        assert '<nav aria-label="Pages" class="sidenav">' in html, path
        assert "topbar" not in html
    rule = re.search(r"\.sidenav\s*\{([^}]*)\}", CSS).group(1)
    assert "position: fixed" in rule  # phone default: the bottom bar
    assert "bottom: 0" in rule and "env(safe-area-inset-bottom)" in rule
    assert "--tab-h: 56px" in CSS and "--strip-h: 45px" in CSS
    assert "topbar" not in CSS


@pytest.mark.parametrize("who", [PARENT, FAMILY], ids=["parent", "family"])
def test_nav_items_in_order_with_correct_current(db_full, who):
    conn, cfg = db_full
    c = make_client(conn, cfg)
    for path in pages(c, who):
        n = nav(c.get(path, headers=who).text)
        links = re.findall(r'<a class="nav-item[^"]*" href="([^"]*)"', n)
        assert links == ["/", "/patient/twin_a", "/patient/twin_b"]
        if path == "/":
            assert re.search(r'<a class="nav-item nav-home is-current" href="/" aria-current="page">', n)
            assert n.count("is-current") == 1
        elif "/note/" in path:
            assert re.search(
                r'<a class="nav-item twin-1 is-current" href="/patient/twin_a" title="Twin A" aria-label="Twin A \(current\)" aria-current="true">',
                n,
            )
            assert n.count("is-current") == 1
        else:
            key = path.rsplit("/", 1)[1]
            cur = re.findall(r'<a class="nav-item [^"]*is-current" href="([^"]*)"[^>]*aria-current="page"', n)
            assert cur == [f"/patient/{key}"]
            assert n.count("is-current") == 1
        # the current item carries a check mark: not colour alone
        assert n.count('class="icon check"') == 1


def test_note_badge_is_visibly_distinct():
    assert re.search(r"\.note-badge\s*\{[^}]*border: 2px dashed var\(--twin\)", CSS)


def test_section_strip_has_no_fade_and_ring_is_inside():
    assert "mask" not in CSS
    assert re.search(r"\.jump a:focus-visible\s*\{[^}]*outline-offset: -3px", CSS)


# 2. overview tiles -----------------------------------------------------------------------
def test_overview_tiles_hold_both_twins_before_detail_rows(db_full):
    conn, cfg = db_full
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    tiles_at, cards_at = (
        html.index('<section class="tiles"'),
        html.index('<div class="cards">'),
    )
    assert tiles_at < cards_at
    tiles = re.findall(
        r'<article class="tile twin-(\d)".*?</article>',
        html[tiles_at:cards_at],
        re.DOTALL,
    )
    assert tiles == ["1", "2"]
    for m in re.finditer(
        r'<article class="tile twin-\d".*?</article>',
        html[tiles_at:cards_at],
        re.DOTALL,
    ):
        t = m.group(0)
        assert re.search(
            r'<a href="/patient/twin_[ab]">', t
        )  # tap target to the detail page
        for label in ("Weight", "Brady today", "Follow-ups"):
            assert f"<dt>{label}" in t
        assert "Not in notes" in t or "None" in t or "event" in t  # one plain brady phrase
        assert t.count("may be incomplete") <= 1  # one qualifier at most, only when partial
        assert t.index("Weight") < t.index("Brady today") < t.index("Follow-ups")
        assert (
            "Respiratory" not in t and "Who visited" not in t
        )  # only the glance facts
    assert (
        'class="row-label">Respiratory support' in html[cards_at:]
    )  # still one tap deeper
    assert (
        "Who visited" in html[cards_at:] and "Latest notable event" in html[cards_at:]
    )
    assert html.index('class="banner') < tiles_at  # the follow-up banner stays on top


def test_tiles_have_no_hidden_facts_lost(db_full):
    conn, cfg = db_full
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    for needle in (
        "Growth",
        "Feeding",
        "Bradycardia tracker",
        "New results",
        "How to read this",
    ):
        assert needle in html, needle


# 3. status line --------------------------------------------------------------------------
def one_line(block: str) -> None:
    assert block.count('<p class="status-line">') == 1
    assert re.search(
        r'<div class="status-row">\s*<p class="status-line">.*?</p>\s*(<form|</div>)',
        block,
        re.DOTALL,
    )


def test_status_ok_is_one_line_with_icon_refresh_for_parent(db_full):
    conn, cfg = db_full
    c = make_client(conn, cfg)
    b = status_block(c.get("/", headers=PARENT).text)
    one_line(b)
    assert re.search(r"Updated .*?ago", b) and "&#10003;" in b
    assert (
        'class="button button-icon"' in b
        and '<span class="btn-label">Refresh</span>' in b
    )
    assert "<svg" in b
    f = status_block(c.get("/", headers=FAMILY).text)
    one_line(f)
    assert "<form" not in f and "Refresh" not in f.replace("Try Refresh", "")


def test_status_never_run(empty):
    conn, cfg = empty
    b = status_block(make_client(conn, cfg).get("/", headers=PARENT).text)
    one_line(b)
    assert "Updated never" in re.sub(r"<[^>]+>", "", b)


def test_status_failed_keeps_text_and_stays_compact(empty):
    conn, cfg = empty
    _fail(conn)
    b = status_block(make_client(conn, cfg).get("/", headers=PARENT).text)
    one_line(b)
    assert "Update failed." in b and "Last successful update:" in b and "&#9888;" in b
    assert "The numbers below may be out of date." in b


def test_status_running_is_one_line(db):
    gate = threading.Event()
    c, runner = make(db, Fake(gate=gate))
    try:
        c.post("/refresh", headers=PARENT)
        b = status_block(c.get("/", headers=PARENT).text)
        one_line(b)
        assert (
            "Refreshing..." in b
            and 'hx-get="/refresh/status"' in b
            and " disabled" in b
        )
    finally:
        gate.set()
        runner.join(5)


# 4. detail page order --------------------------------------------------------------------
def test_detail_order_header_followups_keyfacts_summary_then_strip_order(db_full):
    conn, cfg = db_full
    c = make_client(conn, cfg)
    html = c.get("/patient/twin_a", headers=PARENT).text
    ids = [
        "header",
        "followups",
        "keyfacts",
        "summary",
        "growth",
        "brady",
        "feeds",
        "tests",
        "notes",
    ]
    pos = [html.index(f'id="{i}"') for i in ids]
    assert pos == sorted(pos)
    strip = re.search(r'<div class="sections">(.*?)</div>', html, re.DOTALL).group(1)
    anchors = re.findall(r'href="#([a-z]+)"', strip)
    page_order = [a for a in ids if a in anchors]
    assert anchors == page_order
    assert anchors[0] == "followups" and "summary" in anchors


def test_key_fact_tiles_and_summary_fold(db_full):
    conn, cfg = db_full
    html = make_client(conn, cfg).get("/patient/twin_a", headers=PARENT).text
    kf = re.search(r'<section id="keyfacts".*?</section>', html, re.DOTALL).group(0)
    assert [x for x in ("Weight", "Brady today", "Feeding") if f"<dt>{x}" in kf] == [
        "Weight",
        "Brady today",
        "Feeding",
    ]
    assert "stat-sub" in kf


@pytest.mark.parametrize(
    "who,expect", [(PARENT, True), (FAMILY, False)], ids=["parent", "family"]
)
def test_parent_only_controls_unchanged(db_full, who, expect):
    conn, cfg = db_full
    c = make_client(conn, cfg)
    html = c.get("/patient/twin_a", headers=who).text
    assert ("Mark reviewed" in html) is expect
    assert ('id="summary"' in html) and (
        ("Regenerate now" in html) is expect or "No summary yet" in html or not expect
    )
    assert ('hx-post="/patient/twin_a/summary"' in html) is (
        expect and "Regenerate now" in html
    )
    assert ('action="/refresh"' in html) is expect


def test_ids_of_parent_controls_kept(db_full):
    conn, cfg = db_full
    html = make_client(conn, cfg).get("/patient/twin_a", headers=PARENT).text
    assert 'id="summary"' in html and 'id="followups"' in html and 'id="status"' in html


# 5. colours -----------------------------------------------------------------------------
def test_palette_script_numbers_meet_the_rules():
    sys.path.insert(0, str(ROOT / "scripts"))
    import palette_check as pc

    light, dark = pc.blocks()
    for t in (light, dark):
        for k in pc.TEXT_ON_SURFACES:
            assert pc.ratio(t[k], t["color-surface"]) >= 4.5, k
            assert pc.ratio(t[k], t["color-raised"]) >= 4.5, k
        assert pc.ratio(t["color-border-strong"], t["color-surface"]) >= 3
        assert pc.ratio(t["color-outline"], t["color-bg"]) >= 2.0
        assert pc.de(t["subject-summary"], t["twin-a"]) > 40  # Summary is not lilac
        assert pc.de(t["subject-summary"], t["subject-notes"]) >= 25
    for t in (light, dark):
        for m in (pc.PROTAN, pc.DEUTAN):
            assert pc.de(t["subject-feeds"], t["subject-followups"], m) >= 14
            assert pc.de(t["color-primary"], t["twin-a-text"], m) >= 9
    for m in (pc.PROTAN, pc.DEUTAN):
        assert pc.de(dark["subject-feeds"], dark["subject-growth"], m) >= 20


def test_links_underlined_and_neutral_rows_hollow():
    assert re.search(r"^a \{[^}]*text-decoration: underline", CSS, re.MULTILINE)
    assert re.search(
        r"\.row > summary::before \{[^}]*background: var\(--subject, transparent\)", CSS
    )
    assert (
        "subject-notes"
        not in re.sub(r"--subject-notes:[^;]*;", "", CSS).split(".subj-notes")[0]
    )


def test_long_twin_label_stays_readable_in_the_switcher(db_full):
    from dataclasses import replace

    conn, cfg = db_full
    first, second = cfg.patients
    renamed = replace(
        cfg, patients=(replace(first, label="Twin A (long label here)"), second)
    )
    html = make_client(conn, renamed).get("/", headers=PARENT).text
    assert 'title="Twin A (long label here)"' in nav(html)
    assert cfg_for(())  # helper import used
