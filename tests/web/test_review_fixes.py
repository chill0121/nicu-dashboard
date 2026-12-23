# ruff: noqa: F811
"""Design review, 2026-12-23: brady help and minimums, bottles, notable event, labs (invented data)."""
import re

from nicu.web import app as app_mod
from nicu.web.charts import day_marks
from nicu.web.views import build_detail, build_overview
from tests.web.test_path_home import ago, put, section
from tests.web.test_path_home import rows as step_rows
from tests.web.test_task7b import NOW, empty, get, text_of  # noqa: F401


def visit(conn, doc, role="nurse", **kw):
    conn.execute("INSERT INTO visits VALUES ('twin_a',?,?,?)", (doc, ago(**kw), role))


def event(conn, doc, count, stim="none", quote=None, **kw):
    visit(conn, doc, **kw)
    put(conn, "brady_events", doc_id=doc, at=ago(**kw), count=count, count_stated=int(count is not None),
        kind="current", stimulation=stim, quote=quote or doc)


def test_tile_says_at_least_and_that_help_was_needed(empty):
    conn, cfg = empty
    event(conn, "d1", 1, "tactile", hours=1)
    put(conn, "brady_events", doc_id="d1", at=ago(hours=1), count_stated=0, kind="standing", stimulation="none",
        quote="occasional events")
    c = build_overview(conn, cfg, NOW).cards[0]
    assert c.brady_value == "At least 1 event" and c.brady_help == "needed help"
    assert "needed help" in text_of(get(conn, cfg, "/").text)


def test_several_events_with_help_do_not_claim_how_many(empty):
    conn, cfg = empty
    event(conn, "d1", 3, "other", hours=1)
    assert build_overview(conn, cfg, NOW).cards[0].brady_help == "at least 1 needed help"


def test_self_resolved_events_do_not_mention_help(empty):
    conn, cfg = empty
    event(conn, "d1", 2, hours=1)
    assert build_overview(conn, cfg, NOW).cards[0].brady_help == ""
    assert "Last needing help" not in section(conn, cfg)[1]


def test_week_text_counts_days_without_a_number(empty):
    conn, cfg = empty
    event(conn, "d1", 1, "tactile", days=3)
    event(conn, "d2", None, days=2)
    event(conn, "d3", None, days=1)
    vm = build_detail(conn, cfg, "twin_a", NOW)
    assert vm.brady.total_text == ("Last 7 days: at least 1 event, plus events without a count on 2 other days. "
                                   "Help was needed on 1 day.")
    assert "3 days ago" in step_rows(section(conn, cfg)[1])["Last needing help"]


def test_week_text_when_nothing_was_counted(empty):
    conn, cfg = empty
    event(conn, "d2", None, days=2)
    assert build_detail(conn, cfg, "twin_a", NOW).brady.total_text == "Last 7 days: events without a count on 1 day."


def test_week_text_with_plain_counts(empty):
    conn, cfg = empty
    event(conn, "d1", 2, days=3)
    assert build_detail(conn, cfg, "twin_a", NOW).brady.total_text == "Last 7 days: 2 events."


def test_strip_tells_uncounted_from_unknown_and_not_in_notes(empty):
    conn, cfg = empty
    event(conn, "d1", 2, "tactile", days=3)
    event(conn, "d2", None, days=2)
    marks = build_detail(conn, cfg, "twin_a", NOW).brady.marks
    kinds = [m[2] for m in marks]
    assert kinds[-4:-1] == ["count-help", "some", "blank"]
    svg = day_marks(marks, top=8)
    assert ">1+<" in svg and ">help<" in svg and ">\u2013<" in svg
    for word in ("1+", "help", "\u2013"):
        assert word in app_mod.BRADY_LEGEND


def test_brady_bars_share_one_scale():
    def height(n):
        svg = day_marks([("Mon", n, "count", "t")], top=8)
        return float(re.search(r'<rect[^>]*height="([\d.]+)"', svg).group(1))
    assert height(1) < height(4) < height(8) == height(20)


def test_bottles_are_named_as_bottles(empty):
    conn, cfg = empty
    for v in (22, 7):
        put(conn, "feeds", at=ago(hours=2), volume_ml=v, route="not_stated", quote="Nippled 22 ml and 7 ml.")
    put(conn, "oral_totals", at=ago(hours=9), percent=6, period="24h")
    t = text_of(get(conn, cfg, "/patient/twin_a").text)
    assert "last feed" not in t.lower().replace("latest feed", "")
    assert "29 mL" in t and "22, 7" in t
    steps = step_rows(section(conn, cfg)[1])
    assert "6%" in steps["By mouth"] and "29 mL" in steps["Latest bottles"] and "note today" in steps["Latest bottles"]
    assert "latest bottles (22, 7)" in text_of(get(conn, cfg, "/").text)
    put(conn, "intakes", at=ago(hours=9), total_ml=400)
    t = text_of(get(conn, cfg, "/").text)
    assert "400 mL" in t and "bottles 29 mL (22, 7)" in t


def test_notable_event_shows_what_the_note_says(empty):
    conn, cfg = empty
    put(conn, "note_events", at=ago(hours=2), category="new_diagnosis", quote="Small hernia near the navel")
    c = build_overview(conn, cfg, NOW).cards[0]
    assert c.notable_text.startswith("Small hernia near the navel, today")
    assert "New diagnosis mentioned" not in c.notable_text


def test_notable_event_without_words_is_left_out(empty):
    conn, cfg = empty
    put(conn, "note_events", at=ago(hours=2), category="new_diagnosis", quote="")
    assert build_overview(conn, cfg, NOW).cards[0].notable_text == "not stated"
    assert "Latest notable event" not in get(conn, cfg, "/").text


def lab(conn, name, value=1.0, flag="", text=None, seen_days=9, **kw):
    conn.execute("INSERT INTO labs (patient_key, resource_id, code, name, value, value_text, unit, flag, at, first_seen,"
                 " ref_low, ref_high) VALUES ('twin_a',?,?,?,?,?,'mg/dL',?,?,?,70,99)",
                 (name, name, name, value, text, flag, ago(**kw), ago(days=seen_days)))
    conn.commit()


def test_labs_show_new_and_recently_flagged_and_fold_the_rest(empty):
    conn, cfg = empty
    lab(conn, "Newone", days=0, seen_days=0)
    lab(conn, "Recentflag", flag="L", days=5)
    lab(conn, "Oldflag", flag="LL", days=19)
    lab(conn, "Plain", days=4)
    lab(conn, "SITE", value=None, text="Not entered", days=0, seen_days=0)
    lab(conn, "Glucose, POC", value=64, flag="L", days=0, seen_days=0)
    html = get(conn, cfg, "/patient/twin_a").text
    sec = re.search(r'<section id="tests".*?</section>', html, re.DOTALL).group(0)
    top, fold = sec.split('<details class="explain more-labs">')
    assert "Newone" in top and "Recentflag" in top and "Plain" not in top and "Oldflag" not in top
    assert "Show 2 older results" in fold and "Oldflag" in fold and "Plain" in fold
    assert "SITE" not in sec and "Glucose" not in sec
    assert build_overview(conn, cfg, NOW).cards[0].new_results_text == "2 new in the last 24 h"  # sugar, not SITE


def test_a_flagged_sugar_links_to_blood_sugar(empty):
    conn, cfg = empty
    lab(conn, "Glucose, POC", value=64, flag="L", days=0, seen_days=0)
    fu = get(conn, cfg, "/patient/twin_a").text.split('id="followups"')[1].split("</section>")[0]
    assert 'href="#glucose"' in fu


def test_tracker_line_agrees_with_the_tile(empty):
    conn, cfg = empty
    event(conn, "d1", 1, "tactile", hours=1)
    put(conn, "brady_events", doc_id="d1", at=ago(hours=1), count_stated=0, kind="standing", stimulation="none",
        quote="occasional events")
    vm = build_detail(conn, cfg, "twin_a", NOW)
    assert vm.brady.text == "Events today: at least 1 event, needed help. Last event: today"


def test_specimen_details_are_left_out_under_their_long_names(empty):
    conn, cfg = empty
    for name in ("SITE, CAPILLARY, POC", "SAMPLE TYPE, CAP, POC", "HEMODILUTION, VEN, POC", "DLVY SYSTEM, CAP, POC"):
        lab(conn, name, value=None, text="x", days=1)
    lab(conn, "SODIUM, CAPILLARY, POC", days=1)
    assert [x.name for x in build_detail(conn, cfg, "twin_a", NOW).labs] == ["SODIUM, CAPILLARY, POC"]


def test_a_day_with_events_over_an_unclear_period_is_not_called_missing(empty):
    conn, cfg = empty
    visit(conn, "d1", days=2)
    put(conn, "brady_events", at=ago(days=2), count=4, count_stated=1, kind="current", stimulation="none",
        period_text="past few days")
    assert build_detail(conn, cfg, "twin_a", NOW).brady.marks[-3][2] == "unknown"
