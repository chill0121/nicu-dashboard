"""Task 6b: fixes from the overview design review (synthetic data only)."""

import re
from datetime import timedelta

import pytest

from nicu.derive import brady
from nicu.store import runs
from nicu.store.db import connect
from nicu.synthetic.generator import generate_stay
from nicu.web.charts import day_marks
from nicu.web.views import build_overview
from tests.web.test_overview_page import FAMILY, PARENT, cfg_for, make_client
from tests.web.test_views_overview import NOW, TZ


def text_of(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


@pytest.fixture
def empty(tmp_path):
    conn = connect(tmp_path)
    yield conn, cfg_for(generate_stay().patients)
    conn.close()


def _add_feeding(conn, doc="d1", at="2031-03-31T18:00:00+00:00"):
    conn.execute(
        "INSERT INTO intakes (patient_key, doc_id, at, total_ml, ml_per_kg, quote)"
        " VALUES ('twin_a',?,?,328,226.7,'q')", (doc, at))
    conn.execute(
        "INSERT INTO idfs_scores (patient_key, doc_id, at, readiness, quality)"
        " VALUES ('twin_a',?,?,1,4)", (doc, at))
    conn.commit()


# 1: empty twin ------------------------------------------------------------------------
def test_empty_twin_has_no_reassurance(empty):
    conn, cfg = empty
    t = text_of(make_client(conn, cfg).get("/", headers=PARENT).text)
    assert "Nothing flagged" not in t
    assert t.count("Nothing stated in the notes yet") >= 2  # both tiles say so, nothing reassuring
    assert "No follow-up items read yet" in t
    vm = build_overview(conn, cfg, NOW)
    assert all(not c.has_data for c in vm.cards)


def test_reassurance_only_for_twin_with_data(empty):
    conn, cfg = empty
    _add_feeding(conn)
    t = text_of(make_client(conn, cfg).get("/", headers=PARENT).text)
    vm = build_overview(conn, cfg, NOW)
    assert vm.cards[0].has_data and not vm.cards[1].has_data
    assert t.count("Nothing flagged. The care team is the authority.") >= 1
    assert "Nothing stated in the notes yet" in t  # Twin B tile: no follow-up reassurance


# 2 / 9: banner -------------------------------------------------------------------------
def test_banner_per_twin_links_and_count_without_target(db_two):
    conn, cfg, app_mod = db_two
    from dataclasses import replace

    from nicu.web.views import FollowUpVM

    real = app_mod.build_overview
    item = FollowUpVM("k1", "Eye exam", "other", "From note", False, "", True)

    def both(c, cf, now):
        vm = real(c, cf, now)
        cards = [replace(x, followups=[item]) for x in vm.cards]
        return replace(vm, cards=cards, followup_count=2)

    app_mod.build_overview = both
    try:
        r = make_client(conn, cfg).get("/", headers=PARENT)
    finally:
        app_mod.build_overview = real
    assert re.search(r'href="/patient/twin_a#followups"[^>]*>\s*Twin A: 1 item to follow up on', r.text)
    assert re.search(r'href="/patient/twin_b#followups"[^>]*>\s*Twin B: 1 item to follow up on', r.text)

    def nocards(c, cf, now):
        vm = real(c, cf, now)
        return replace(vm, followup_count=3)

    app_mod.build_overview = nocards
    try:
        page = make_client(conn, cfg).get("/", headers=PARENT).text
    finally:
        app_mod.build_overview = real
    banner = text_of(re.search(r'<section class="banner.*?</section>', page, re.DOTALL).group(0))
    assert "3 items to follow up on" in banner
    assert "Nothing flagged" not in banner


@pytest.fixture
def db_two(empty):
    from nicu.web import app as app_mod

    conn, cfg = empty
    return conn, cfg, app_mod


# 3: not-stated weight --------------------------------------------------------------------
def test_empty_weight_is_muted_and_collapsed(empty):
    conn, cfg = empty
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    assert html.count('class="weight-value is-empty"') == 2  # one per twin
    assert text_of(html).count("Nothing stated in the notes yet") == 4  # tile and details, per twin
    assert html.count('<span class="row-label">Feeding</span>') == 0  # repeated rows collapsed
    assert html.count("Latest notable event") == 0


def test_weight_not_stated_alone_is_muted_but_rows_stay(empty):
    conn, cfg = empty
    _add_feeding(conn)  # feeding stated, weight not
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    assert '<p class="weight-value is-empty">not stated</p>' in html
    assert html.count('<span class="row-label">Feeding</span>') == 1  # Twin A only


# 4: brady line -----------------------------------------------------------------------------
def _brady_timed(conn):
    conn.execute(
        "INSERT INTO visits (patient_key, doc_id, at, role) VALUES ('twin_a','b1',?,'nurse')",
        ("2031-03-31T15:00:00+00:00",))
    conn.execute(
        "INSERT INTO brady_events (patient_key, doc_id, at, count, count_stated, time_text,"
        " event_date_text, period_text, quote)"
        " VALUES ('twin_a','b1','2031-03-31T15:00:00+00:00',2,2,'2:15 AM',NULL,NULL,'q')")
    conn.commit()


def test_brady_line_labelled_with_absolute_time(empty):
    conn, cfg = empty
    _brady_timed(conn)
    t = brady.tracker(conn, "twin_a", TZ, NOW)
    c = build_overview(conn, cfg, NOW).cards[0]
    assert c.brady_text.startswith(f"Events today: {t.today_text}. Last event: ")
    assert t.since_last_text in c.brady_text
    assert " · " in c.brady_text and ("AM" in c.brady_text or "PM" in c.brady_text)


def test_count_only_brady_not_reworded(empty):
    conn, cfg = empty
    conn.execute(
        "INSERT INTO visits (patient_key, doc_id, at, role) VALUES ('twin_a','d1',?,'nurse')",
        ("2031-03-31T15:00:00+00:00",))
    conn.execute(
        "INSERT INTO brady_events (patient_key, doc_id, at, count, count_stated, time_text,"
        " event_date_text, period_text, quote)"
        " VALUES ('twin_a','d1','2031-03-31T15:00:00+00:00',3,3,NULL,NULL,NULL,'q')")
    conn.commit()
    c = build_overview(conn, cfg, NOW).cards[0]
    assert "Last event: last recorded" in c.brady_text
    assert "hour" not in c.brady_text.lower() and " h " not in c.brady_text


# 5: strip ------------------------------------------------------------------------------------
def test_day_marks_three_distinct_marks():
    svg = day_marks([
        ("Thu", 2, "count", "Thu: 2 events"),
        ("Sun", 0, "none", "Sun: none reported"),
        ("Mon", None, "unknown", "Mon: not stated"),
    ])
    assert ">Thu<" in svg and ">Sun<" in svg and ">Mon<" in svg
    assert "<title>Thu: 2 events</title>" in svg
    assert "<title>Sun: none reported</title>" in svg
    assert "<title>Mon: not stated</title>" in svg
    assert ">2<" in svg and ">0<" in svg and ">?<" in svg
    assert "stroke-dasharray" in svg  # not-stated is dashed
    assert svg.count('fill="none"') >= 2  # hollow marks
    assert "none_reported" not in svg and "not_stated" not in svg
    assert "none reported" in re.search(r'aria-label="([^"]*)"', svg).group(1)


def test_day_marks_escapes_and_empty():
    assert "<script" not in day_marks([("<script>", 1, "count", "<script>x")])
    assert day_marks([]).startswith("<svg")


def test_card_strip_has_legend_and_human_titles(empty):
    conn, cfg = empty
    _brady_timed(conn)
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    assert "none_reported" not in html and "not_stated" not in html
    assert "Hollow 0 is none reported" in html


# 6: absolute times ------------------------------------------------------------------------------
def test_visits_and_notable_show_absolute_time(empty):
    conn, cfg = empty
    conn.execute(
        "INSERT INTO visits (patient_key, doc_id, at, role) VALUES ('twin_a','d1',?,'nurse')",
        ("2031-03-30T20:00:00+00:00",))
    conn.execute(
        "INSERT INTO note_events (patient_key, doc_id, at, category, needs_followup, quote)"
        " VALUES ('twin_a','d1','2031-03-30T20:00:00+00:00','transfusion',0,'q')")
    conn.commit()
    c = build_overview(conn, cfg, NOW).cards[0]
    assert re.fullmatch(r"yesterday · \w{3} \d{1,2}:\d{2} [AP]M", c.visits[0][1])
    assert re.search(r"yesterday · \w{3} \d{1,2}:\d{2} [AP]M$", c.notable_text)


def test_updated_shows_relative_and_absolute(empty):
    conn, cfg = empty
    r = runs.start_run(conn, "pipeline", NOW - timedelta(hours=50))
    runs.record_patient_result(conn, r, "twin_a", runs.PatientResult(status="ok"))
    runs.finish_run(conn, r, NOW - timedelta(hours=50))
    vm = build_overview(conn, cfg, NOW)
    assert re.fullmatch(r"2 days ago · \w{3} \d{1,2}:\d{2} [AP]M", vm.updated_at_text)
    assert vm.run_state == "ok"


def test_never_only_without_runs(empty):
    conn, cfg = empty
    vm = build_overview(conn, cfg, NOW)
    assert vm.updated_at_text == "never" and vm.run_state == "none"


# 7: note links --------------------------------------------------------------------------------------
def test_tag_links_to_source_note_when_id_known(empty):
    conn, cfg = empty
    _add_feeding(conn, doc="docF")
    c = build_overview(conn, cfg, NOW).cards[0]
    assert c.links["feeding_text"] == "docF"
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    assert re.search(r'<a class="tag" href="/patient/twin_a#note-docF">from note</a>', html)
    assert build_overview(conn, cfg, NOW).cards[1].links == {}


def test_no_link_when_id_unknown(empty):
    conn, cfg = empty
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    assert "#note-" not in html


# 8: who visited -----------------------------------------------------------------------------------
def test_visits_row_lists_every_entry_when_opened(empty):
    conn, cfg = empty
    for i, role in enumerate(["nurse", "dietitian", "lactation", "music_therapy", "physician"]):
        conn.execute(
            "INSERT INTO visits (patient_key, doc_id, at, role) VALUES ('twin_a',?,?,?)",
            (f"v{i}", f"2031-03-3{1 if i < 2 else 0}T1{i}:00:00+00:00", role))
    conn.commit()
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    assert "Show all" not in html  # round 4: no second fold; the open row lists everything
    row = html.split('<span class="row-label">Who visited</span>')[1].split("</details>")[0]
    assert "5 recent" in row
    assert row.count("<li>") == 5  # more than the old limit of 3
    for role in ("Nurse", "Dietitian", "Lactation", "Music therapy", "Physician"):
        assert role in row


# 10: failed status -----------------------------------------------------------------------------------
def _fail(conn, with_success=True):
    if with_success:
        ok = runs.start_run(conn, "pipeline", NOW - timedelta(hours=30))
        runs.record_patient_result(conn, ok, "twin_a", runs.PatientResult(status="ok"))
        runs.finish_run(conn, ok, NOW - timedelta(hours=30))
    bad = runs.start_run(conn, "pipeline", NOW - timedelta(hours=1))
    runs.record_patient_result(conn, bad, "twin_a", runs.PatientResult(status="error"))
    runs.finish_run(conn, bad, NOW - timedelta(hours=1))


def test_failed_status_neutral_with_next_step(empty):
    conn, cfg = empty
    _fail(conn)
    vm = build_overview(conn, cfg, NOW)
    assert vm.run_state == "failed"
    p = text_of(make_client(conn, cfg).get("/", headers=PARENT).text)
    assert f"Update failed. Last successful update: {vm.updated_at_text}." in p
    assert "The numbers below may be out of date. Try Refresh, or ask the care team." in p
    f = text_of(make_client(conn, cfg).get("/", headers=FAMILY).text)
    assert "The numbers below may be out of date. Ask a parent to refresh." in f
    assert "Try Refresh" not in f
    css = make_client(conn, cfg).get("/static/app.css", headers=PARENT).text
    block = re.search(r"\.status-failed\s*{[^}]*}", css).group(0)
    assert "alert" not in block


def test_failed_with_no_success_ever(empty):
    conn, cfg = empty
    _fail(conn, with_success=False)
    t = text_of(make_client(conn, cfg).get("/", headers=PARENT).text)
    assert "Update failed. No successful update yet." in t
    assert "Updated never" not in t


# 12: feeding wording ---------------------------------------------------------------------------------
def test_feeding_wording_and_no_idfs_explainer(empty):
    conn, cfg = empty
    _add_feeding(conn)
    c = build_overview(conn, cfg, NOW).cards[0]
    assert "intake 328 mL in the last 24 h (226.7 mL/kg/day)" in c.feeding_text
    assert "Feeding-skills score (IDFS): readiness 1, quality 4, as written in the notes" in c.feeding_text
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    assert "what is this?" not in html and "not simply better" not in html


# nits -----------------------------------------------------------------------------------------------
def test_no_measured_tag_on_card(db_full):
    conn, cfg = db_full
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    assert ">measured<" not in html


def test_weight_change_minus_and_caption(db_full):
    conn, cfg = db_full
    vm = build_overview(conn, cfg, NOW)
    for c in vm.cards:
        assert "-" not in c.weight_change_text.split(" g")[0] or c.weight_change_text == "not stated"
        if c.weight_change_text.startswith("−"):
            assert re.search(r"down \d", c.weight_change_text)
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    assert ">7 days<" in html


@pytest.fixture
def db_full(tmp_path):
    from nicu.synthetic.load import load_synthetic

    conn = connect(tmp_path)
    stay = generate_stay()
    load_synthetic(conn, stay, NOW)
    yield conn, cfg_for(stay.patients)
    conn.close()


def test_page_chrome(db_full):
    conn, cfg = db_full
    html = make_client(conn, cfg).get("/", headers=PARENT).text
    assert '<h1 class="sr-only">Overview</h1>' in html
    assert "Signed in as" in html
    assert 'class="skip-link" href="#main"' in html and 'id="main"' in html


def test_status_partial_on_detail_page(db_full):
    conn, cfg = db_full
    html = make_client(conn, cfg).get("/patient/twin_a", headers=PARENT).text
    assert 'id="status"' in html and 'aria-live="polite"' in html
    ov = make_client(conn, cfg).get("/", headers=PARENT).text
    assert ov.count('id="status"') == 1


def test_stretched_link_css(db_full):
    conn, cfg = db_full
    css = make_client(conn, cfg).get("/static/app.css", headers=PARENT).text
    assert "inset: 0" in css and "is-empty" in css and "overflow-wrap: anywhere" in css
