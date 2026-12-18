# ruff: noqa: F811
"""Task 11b: summary panel layout, stale notice, source labels, wording nits."""

import re
from datetime import date, timedelta

from nicu.web import charts
from nicu.web.views import _source_links, build_detail
from tests.web.test_overview_page import NOW, PARENT, db  # noqa: F401
from tests.web.test_task11 import (
    KEY,
    full_facts,
    get,
    item,
    save,
    summary_block,
    text_of,
)


def many(n):
    return [item(f"Item {i} was noted.", "wt:2026-12-14") for i in range(n)]


def test_followups_fold_counts_unreviewed_and_replaces_header_chip(db):
    conn, cfg = db
    vm = build_detail(conn, cfg, KEY, NOW)
    html = get(conn, cfg)[0].text
    n = vm.unreviewed_followups
    assert n == sum(1 for f in vm.followups if not f.reviewed)
    assert "followup-chip" not in html  # the card right below says it; no second chip
    if n:
        m = re.search(r'<h2 id="h-followups"><span aria-hidden="true">&#9888;</span> (\d+) to follow up on', html)
        assert m and int(m.group(1)) == n
        assert html.index('id="followups"') < html.index('id="summary"')
    else:
        assert "to follow up on</h2>" not in html.replace("To follow up on</h2>", "")


def test_chip_text_singular_and_absent(db):
    conn, cfg = db
    html = get(conn, cfg)[0].text
    assert "1 follow-ups below" not in html


def test_first_section_open_rest_folded_behind_show_full_summary(db):
    conn, cfg = db
    save(conn, full_facts(conn))
    block = summary_block(get(conn, cfg)[0].text)
    head, fold = block.split('<details class="summary-rest summary-fold">')
    assert "<h3>Progress</h3>" in head and "<h3>Concerns</h3>" not in head
    assert "<summary>Show full summary</summary>" in fold
    for title in ("Concerns", "Goals", "Questions to ask the care team"):
        assert f"<h3>{title}</h3>" in fold
    # the provenance line and the disclaimer stay visible, outside the fold
    assert "checked against the notes" in head and "Not medical advice" in head


def test_only_four_items_then_show_more(db):
    conn, cfg = db
    facts = {"progress": many(6), "concerns": many(4), "goals": [], "questions_for_team": []}
    save(conn, facts)
    block = summary_block(get(conn, cfg)[0].text)
    prog, conc = block.split("<h3>Concerns</h3>")
    assert "Show 2 more" in prog and "more</summary>" not in conc
    shown, rest = prog.split("Show 2 more")
    assert shown.count('class="summary-item"') == 4 and rest.count('class="summary-item"') == 2


def test_time_statement_and_stale_notice(db):
    conn, cfg = db
    save(conn, full_facts(conn), created=NOW - timedelta(hours=40))
    block = summary_block(get(conn, cfg)[0].text)
    t = text_of(block)
    assert re.search(r"Written (yesterday|\d+ days ago|today) · \w{3} \d+:\d\d [AP]M\. "
                     r"Covers notes through \w{3} \w{3} \d+, \d+:\d\d [AP]M\.", t)
    assert t.count("Written") == 1 and "Through yesterday" not in t
    assert '<p class="notice">' in block
    assert "ago" not in re.search(r'<p class="notice">(.*?)</p>', block, re.DOTALL).group(1)
    fresh = summary_block(get(save(conn, full_facts(conn)) or conn, cfg)[0].text)
    assert 'class="notice"' not in fresh


def test_sources_are_inline_with_separators_not_commas(db):
    conn, cfg = db
    save(conn, full_facts(conn))
    block = summary_block(get(conn, cfg)[0].text)
    src = re.findall(r'<p class="muted summary-sources">(.*?)</p>', block, re.DOTALL)
    assert src and all(", <a" not in s and "</a>," not in s for s in src)
    assert any("&middot;" in s for s in src)
    css = (db_css := get(conn, cfg)[1].get("/static/app.css", headers=PARENT).text)
    assert re.search(r"\.summary-sources a\s*{[^}]*min-height: 44px", css) and db_css


def test_colliding_note_labels_get_time_and_stay_unique():
    notes = {"d1": ("nursing note, Dec 15", "nursing note, Dec 15, 4:30 PM"),
             "d2": ("nursing note, Dec 15", "nursing note, Dec 15, 7:15 PM"),
             "d3": ("progress note, Dec 14", "progress note, Dec 14, 8:00 AM")}
    links = _source_links(["note:d1", "note:d2", "note:d3"], notes, ({}, {}), True)
    labels = [x.label for x in links]
    assert labels == ["nursing note, Dec 15, 4:30 PM", "nursing note, Dec 15, 7:15 PM",
                      "progress note, Dec 14"]
    assert len({x.href for x in links}) == 3


def test_regenerate_hint(db):
    conn, cfg = db
    save(conn, full_facts(conn))
    assert "A new summary is also written every morning." in text_of(summary_block(get(conn, cfg)[0].text))


def test_weight_change_has_one_form(db):
    conn, cfg = db
    vm = build_detail(conn, cfg, KEY, NOW)
    assert "(" not in vm.growth.change_text
    assert re.fullmatch(r"(Down|Up) [\d,]+ g since the last weight|No change since the last weight|not stated",
                        vm.growth.change_text)


def test_brady_line_keeps_the_time_group_together(db):
    conn, cfg = db
    html = " ".join(get(conn, cfg)[1].get("/", headers=PARENT).text.split())
    m = re.search(r'Last event: [^<]*? <span class="nowrap">\u00b7 [^<]*', html)
    assert m, "the dot, the time and the tag stay together; the break comes before the dot"


def test_chart_axis_text_is_large_enough():
    svg = charts.line_chart([(date(2026, 12, 1), 1500.0),
                             (date(2026, 12, 2), 1520.0)], unit="g")
    sizes = {int(x) for x in re.findall(r'font-size="(\d+)"', svg)}
    assert sizes and min(sizes) >= 15
