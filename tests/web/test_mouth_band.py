# ruff: noqa: F811
"""The share by mouth leads each overview tile (invented data only)."""
import re

from nicu.web.charts import share_bars, share_strip
from nicu.web.views import build_overview
from tests.web.test_audit_fixes import at
from tests.web.test_latest_shift import nurse, rough
from tests.web.test_path_home import put
from tests.web.test_share_chart import share
from tests.web.test_task7b import NOW, empty, get, text_of  # noqa: F401


def card(conn, cfg):
    return build_overview(conn, cfg, NOW).cards[0]


def tile(conn, cfg):
    return re.search(r'<article class="tile twin-1".*?</article>', get(conn, cfg, "/").text, re.DOTALL).group(0)


def test_the_newest_day_leads_the_tile_with_its_hours_and_comparison(empty):
    conn, cfg = empty
    put(conn, "intakes", doc_id="i", at=at(-1, 14), total_ml=360, ml_per_kg=None)
    share(conn, 2, 57)
    share(conn, 1, 42.2)
    nurse(conn, at(-1, 18, 49), 40)
    c, t = card(conn, cfg), tile(conn, cfg)
    assert c.mouth_value == "42%"
    assert re.fullmatch(r"24 h to 7 AM \w{3} \u00b7 down from 57% \w{3}", c.mouth_sub)
    assert t.index("subj-mouth") < t.index("subj-growth") < t.index("subj-feeds")
    assert t.count("<rect") == 4  # two days, each on its 100% track
    assert text_of(t).count("Latest shift 40% by mouth") == 1
    feeding = re.search(r'<div class="stat subj-feeds">.*?</dd></div>', t, re.DOTALL).group(0)
    assert "by mouth" not in feeding and "360 mL" in feeding


def test_one_day_has_a_number_and_no_bars(empty):
    conn, cfg = empty
    share(conn, 1, 12)
    t = tile(conn, cfg)
    assert card(conn, cfg).mouth_value == "12%" and "24 h to 7 AM" in t and "<rect" not in t


def test_a_rounded_day_says_about_and_all_or_none_is_never_rounded_to(empty):
    conn, cfg = empty
    rough(conn, at(-1, 15))
    assert card(conn, cfg).mouth_value == "about 50%"
    conn.execute("DELETE FROM oral_totals")
    share(conn, 1, 99.6)
    assert card(conn, cfg).mouth_value == "99.6%"


def test_no_band_without_a_recent_share(empty):
    conn, cfg = empty
    assert "subj-mouth" not in tile(conn, cfg)
    share(conn, 6, 12)
    share(conn, 5, 30)
    assert card(conn, cfg).mouth_value == "" and "subj-mouth" not in tile(conn, cfg)


def test_the_overview_shows_the_bars_once_and_the_twin_page_keeps_its_chart(empty):
    conn, cfg = empty
    conn.execute("INSERT INTO visits VALUES ('twin_a','d1',?,'nurse')", (at(-1, 14),))
    share(conn, 2, 12)
    share(conn, 1, 30)
    assert get(conn, cfg, "/").text.count("Share by mouth: ") == 1
    assert 'class="chart share"' in get(conn, cfg, "/patient/twin_a").text


def test_bars_share_one_scale_and_a_missing_day_is_a_dash():
    svg = share_bars([("Mon", 25.0, "a"), ("Tue", None, "b"), ("Wed", 100.0, "c")])
    h = [float(x) for x in re.findall(r'class="bar"[^>]*height="([\d.]+)"', svg)]
    assert len(h) == 2 and h[1] == 4 * h[0]
    assert "\u2013" in svg and ">25<" in svg and 'font-size="13"' in svg


def test_the_band_has_the_first_row_of_the_grid_at_every_width():
    css = " ".join((__import__("pathlib").Path("src/nicu/web/static/app.css")).read_text().split())
    assert '.tile .stats:has(.subj-mouth) { grid-template-areas: "m m" "w f" "r b"; }' in css
    assert css.count('.tile .stats:has(.subj-mouth)') == 2 and '"m" "w" "f" "r" "b"' in css


def test_both_charts_mark_80_percent_over_the_bars_and_under_the_numbers():
    marks = [("Mon", 40.0, "a"), ("Tue", 80.0, "b"), ("Wed", 95.0, "c")]
    for svg in (share_bars(marks), share_strip(marks)):
        line = re.search(r'<line class="goal"[^>]*y1="([\d.]+)"[^>]*y2="([\d.]+)"', svg)
        tops = re.findall(r'<rect class="bar"[^>]* y="([\d.]+)"', svg)
        assert line[1] == line[2] == tops[1]  # an 80% bar just reaches it
        assert ">80%<" in svg and "milestone line at 80%" in svg
        assert svg.rindex("<rect") < line.start() < svg.index("share-num")


def test_the_twin_page_says_what_the_line_is(empty):
    conn, cfg = empty
    conn.execute("INSERT INTO visits VALUES ('twin_a','d1',?,'nurse')", (at(-1, 14),))
    share(conn, 2, 12)
    share(conn, 1, 30)
    assert "Dashed line: 80%, a few days at or above it is the milestone for removing the feeding tube." in (
        " ".join(text_of(get(conn, cfg, "/patient/twin_a").text).split()))
