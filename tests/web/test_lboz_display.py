# ruff: noqa: F811
"""Absolute weights show pounds and ounces beside grams; deltas and scales stay grams only."""

import re
from datetime import date

from nicu.web import charts
from nicu.web.units import fmt_lb_oz, fmt_lb_oz_words
from nicu.web.views import build_detail, build_overview
from tests.web.test_design_r6 import db_full, twin_series  # noqa: F401
from tests.web.test_overview_page import NOW, PARENT, cfg_for, db, make_client  # noqa: F401


def _grams(text):
    return float(re.match(r"([\d,]+) g", text).group(1).replace(",", ""))


def test_card_and_growth_vm_carry_lboz(db):
    conn, cfg = db
    card = build_overview(conn, cfg, NOW).cards[0]
    g = _grams(card.weight_text)
    assert card.weight_lboz == fmt_lb_oz(g) and card.weight_lboz
    assert card.weight_lboz_words == fmt_lb_oz_words(g)
    detail = build_detail(conn, cfg, cfg.patients[0].key, NOW)
    assert detail.growth.latest_lboz == fmt_lb_oz(_grams(detail.growth.latest_text))
    assert detail.card.weight_lboz == card.weight_lboz


def test_overview_tile_and_card_show_secondary_weight(db):
    conn, cfg = db
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    for c in build_overview(conn, cfg, NOW).cards:
        if c.weight_lboz:
            assert f'<span aria-hidden="true">{c.weight_lboz}</span>' in html
            assert c.weight_lboz_words in html
            assert c.weight_text.split(" ")[0] in html  # grams kept
    assert html.count('class="lboz') >= 4  # a tile and a card row per twin
    # the delta stays grams only
    assert not re.search(r"(▲|▼) [\d,]+ g[^<]*lb", html)


def test_detail_keyfacts_and_growth(db):
    conn, cfg = db
    key = cfg.patients[0].key
    html = make_client(conn, cfg).get(f"/patient/{key}", headers=PARENT).text
    vm = build_detail(conn, cfg, key, NOW)
    key_facts = re.search(r'<section id="keyfacts".*?</section>', html, re.DOTALL).group(0)
    growth = re.search(r'<section id="growth".*?</section>', html, re.DOTALL).group(0)
    assert vm.card.weight_lboz in key_facts
    assert vm.growth.latest_lboz in growth
    assert re.search(r"Latest [\d,]+ g \(\d+ (lb \d+ )?oz\) on", growth)
    assert "Scale starts at" in growth and not re.search(r"Scale starts at [^<]*oz", growth)
    assert not re.search(r"(Up|Down) [\d,]+ g[^<]*oz", growth)  # change text: grams only


def test_line_chart_text_alternatives_for_grams_only():
    pts = [(date(2026, 12, 1), 1500.0), (date(2026, 12, 3), 1560.0)]
    svg = charts.line_chart(pts, unit="g")
    assert f"1500 g ({fmt_lb_oz(1500)})" in svg and f"1560 g ({fmt_lb_oz(1560)})" in svg
    assert f"2026-12-03: 1560 g ({fmt_lb_oz(1560)})" in svg
    ticks = re.findall(r'<text class="axis"[^>]*>([^<]*)</text>', svg)
    assert ticks and not any("oz" in t for t in ticks)
    cm = charts.line_chart([(date(2026, 12, 1), 40.5)], unit="cm")
    assert "oz" not in cm and "lb" not in cm


def test_paired_chart_text_alternatives_have_lboz_ticks_do_not():
    svg = charts.paired_line_chart(twin_series())
    assert f"first 1,156 g ({fmt_lb_oz(1156)})" in svg
    assert f"latest 1,543 g ({fmt_lb_oz(1543)})" in svg
    assert ">1,543 g<" in svg  # drawn end label unchanged
    ticks = re.findall(r'<text class="axis"[^>]*>([^<]*)</text>', svg)
    assert ticks and not any("oz" in t for t in ticks)


def test_paired_table_cells(db_full):
    conn, cfg = db_full
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    table = re.search(r'<table class="pair-table">.*?</table>', html, re.DOTALL).group(0)
    cells = re.findall(r"<td>(.*?)</td>", table, re.DOTALL)
    assert cells
    for c in cells:
        if c != "-":
            assert re.search(r"[\d,]+ g", c) and 'class="lboz' in c and "oz" in c
