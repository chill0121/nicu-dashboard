# ruff: noqa: F811
"""Design round 3: one brady wording, compact follow-ups, strip state, calm Refresh.

Synthetic data only.
"""

import re
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from nicu.derive import brady
from nicu.web import app as app_mod
from nicu.web.views import brady_display
from tests.web.test_design_r2 import nav
from tests.web.test_overview_page import FAMILY, PARENT, db, make_client  # noqa: F401
from tests.web.test_review_and_notes import _url, setup  # noqa: F401
from tests.web.test_task6b import db_full  # noqa: F401
from tests.web.test_views_overview import NOW  # noqa: F401

ROOT = Path(__file__).parents[2]
CSS = (ROOT / "src/nicu/web/static/app.css").read_text()
JS = (ROOT / "src/nicu/web/static/app.js").read_text()


class T:
    today_count, day_flags_7d, uncounted_7d, today_overnight = None, {}, frozenset(), False

    def __init__(self, today, day):
        self.today_text, self.last_24h_text = today, day


NS, NONE, PART = brady.TEXT_NOT_STATED, brady.TEXT_NONE, brady.TEXT_NONE_PARTIAL


# 1. brady wording ---------------------------------------------------------------------
@pytest.mark.parametrize(
    "today,day,value,sub,partial",
    [
        ("2 events", "3 events", "2 events", "today \u00b7 last 24 h: 3 events", False),
        ("1 event", "1 event", "1 event", "today", False),
        (NONE, NONE, "None reported", "today", False),
        (PART, NS, "None noted", "part of today", True),
        (NS, PART, "No count in today's notes", "last 24 h: none noted", True),
        (NS, NONE, "No count in today's notes", "last 24 h: none reported", False),
        (NS, NS, "No count in today's notes", "", False),
        (brady.TEXT_SOME, NS, "Events noted, count not stated", "today", False),
    ],
)
def test_brady_display_one_phrase_one_qualifier(today, day, value, sub, partial):
    assert brady_display(T(today, day), True) == (value, sub, partial)


def test_brady_display_never_presents_a_partial_none_as_confirmed():
    for today in (PART, NS):
        v, _, p = brady_display(T(today, PART), True)
        assert v != "None reported" and p
    assert brady_display(T(NS, NS), False) == ("Not in notes yet", "", False)


def _stat(html, cls):
    return re.findall(r'<div class="stat subj-brady">.*?</dd></div>', html, re.DOTALL)


def test_brady_tiles_and_card_share_wording_and_one_tag(db_full):
    conn, cfg = db_full
    c = make_client(conn, cfg)
    for path in ("/", "/patient/twin_a"):
        html = c.get(path, headers=PARENT).text
        stats = _stat(html, "")
        assert stats
        for s in stats:
            assert "not stated" not in s
            assert "may be incomplete" not in s
            assert ('<span class="tag">from notes</span>' in s) == (
                "last 24 h: none noted" in s or "None noted" in s
            )
    d = c.get("/patient/twin_a", headers=PARENT).text
    brady_card = re.search(r'<section id="brady".*?</section>', d, re.DOTALL).group(0)
    assert "may be incomplete" not in brady_card
    assert "not stated" not in brady_card.split("<svg")[0]  # value line, before the marks


def test_legend_wording():
    assert "\u2013: not in the notes" in app_mod.BRADY_LEGEND
    assert "not stated" not in app_mod.BRADY_LEGEND


# 2. detail first screen, follow-up fold -------------------------------------------------
def test_followups_are_one_compact_fold_with_details_inside(db_full):
    conn, cfg = db_full
    html = make_client(conn, cfg).get("/patient/twin_a", headers=PARENT).text
    sec = re.search(r'<section id="followups".*?</section>', html, re.DOTALL).group(0)
    summary = re.search(r"<summary>.*?</summary>", sec, re.DOTALL).group(0)
    assert "2 to follow up on" in summary and "Review" in summary and 'class="fu-first"' in summary
    body = sec.split("</summary>")[1]
    assert "followup-main" in body and "Mark reviewed" in body  # one tap deeper
    assert "followup-main" not in summary and "followup-quote" not in summary
    assert "<details" in sec and " open" not in sec.split(">")[1] + sec.split("<summary>")[0]
    # the key facts follow the compact card directly
    assert html.index('id="followups"') < html.index('id="keyfacts"') < html.index('id="summary"')
    assert "followup-chip" not in html


def test_family_sees_fold_without_review_button(db_full):
    conn, cfg = db_full
    html = make_client(conn, cfg).get("/patient/twin_a", headers=FAMILY).text
    assert "fu-fold" in html and "Mark reviewed" not in html


def test_fold_stays_open_after_a_review(setup):
    _, _, a, _, dk, c = setup
    r = c.post(_url(a, dk), headers={**PARENT, "HX-Request": "true"})
    assert re.search(r'<details class="fu-fold[^"]*" open>', r.text)


def test_app_js_opens_the_fold_on_a_followups_link():
    assert 'el.closest("details")' in JS  # #followups is the details' own section


# 3. section strip ------------------------------------------------------------------------
def test_strip_scroll_padding_gutter_and_current_state():
    assert re.search(r"\.jump \{[^}]*scroll-padding-inline: var\(--space-4\)", CSS)
    assert "padding-right: 40px" in CSS and "width: 40px" in CSS  # arrow sits in its own gutter
    assert '.jump a[aria-current="location"]' in CSS
    assert 'setAttribute("aria-current", "location")' in JS
    assert "scrollLeft" in JS


def test_no_inline_script_and_csp_untouched(db_full):
    conn, cfg = db_full
    r = make_client(conn, cfg).get("/patient/twin_a", headers=PARENT)
    for s in re.findall(r"<script[^>]*>", r.text):
        assert "src=" in s
    assert re.search(r"<script[^>]*></script>", r.text)
    assert not re.search(r"<script>[^<]", r.text)
    assert "default-src 'self'" in r.headers["content-security-policy"]


def test_focus_ring_on_filled_pills_is_two_tone_and_contrasting():
    assert re.search(
        r"a\.nav-item\.is-current:focus-visible[^{]*\{[^}]*outline: 3px solid var\(--focus-on-fill\)[^}]*box-shadow", CSS
    )
    sys.path.insert(0, str(ROOT / "scripts"))
    import palette_check as pc

    light, dark = pc.blocks()
    for t in (light, dark):
        for fill in pc.FOCUS_FILLS:
            assert pc.ratio(t["focus-on-fill"], t[fill]) >= 3
        for fill in ("twin-a", "twin-b"):
            assert pc.ratio(t[fill], t["color-surface"]) >= 3  # the pill itself against the surface
    # light Feeds vs Notes is checked and apart
    for m in (None, pc.PROTAN, pc.DEUTAN):
        assert pc.de(light["subject-feeds"], light["subject-notes"], m) >= 15
    assert ("subject-feeds", "subject-notes") in pc.PAIRS


# 4. duplicates ---------------------------------------------------------------------------
def test_header_does_not_repeat_day_and_days_in_nicu(db_full):
    conn, cfg = db_full
    html = make_client(conn, cfg).get("/patient/twin_a", headers=PARENT).text
    head = re.search(r'<section id="header".*?</section>', html, re.DOTALL).group(0)
    day = re.search(r"Day (\d+)", head).group(1)
    stay = re.search(r"(\d+) days? in NICU", head)
    assert not stay or stay.group(1) != day


def test_overview_shows_each_followup_once_per_level(db_full):
    conn, cfg = db_full
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    assert 'class="followup' not in html  # no list under the tiles
    assert html.count("To follow up on") == 1  # one heading, one banner link per twin, just above the tiles
    for key in ("twin_a", "twin_b"):
        assert html.count(f'href="/patient/{key}#followups"') == 1


# 5. Refresh -------------------------------------------------------------------------------
def test_refresh_is_secondary_not_the_loudest_element(db_full):
    conn, cfg = db_full
    rule = re.search(r"\.status \.button \{([^}]*)\}", CSS).group(1)
    assert "background: transparent" in rule and "var(--color-primary)" not in rule
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    assert 'class="button button-icon"' in html and "Refresh" in html


# 6. twin pills ----------------------------------------------------------------------------
def test_twin_pills_have_aria_label_and_ellipsis_with_a_long_label(db_full):
    conn, cfg = db_full
    long = "Twin A with a very long display label"
    first, second = cfg.patients
    renamed = replace(cfg, patients=(replace(first, label=long), second))
    c = make_client(conn, renamed)
    n = nav(c.get("/patient/twin_a", headers=PARENT).text)
    assert f'title="{long}" aria-label="{long} (current)"' in n
    assert 'aria-label="Twin B"' in n
    assert re.search(r"\.nav-label \{[^}]*max-width: 100%[^}]*-webkit-line-clamp: 2", CSS)
