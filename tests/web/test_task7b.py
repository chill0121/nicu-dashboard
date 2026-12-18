# ruff: noqa: F811
"""Task 7b: fixes from the detail-page design review (synthetic data only)."""

import re
from datetime import timedelta
from pathlib import Path

import pytest

from nicu.store import runs
from nicu.store.db import connect
from nicu.synthetic.generator import generate_stay
from nicu.web import charts
from nicu.web.views import build_detail, build_note, build_overview
from tests.web.test_overview_page import FAMILY, NOW, PARENT, cfg_for, db, make_client  # noqa: F401

CSS = re.sub(
    r"/\*.*?\*/", "", (Path(__file__).parents[2] / "src/nicu/web/static/app.css").read_text(), flags=re.DOTALL
)


def text_of(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def rule(selector: str) -> str:
    """Declarations of every rule whose selector list contains `selector`."""
    out = [
        body
        for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", CSS)
        if selector in [x.strip() for x in sel.split(",")]
    ]
    assert out, selector
    return " ".join(out)


@pytest.fixture
def empty(tmp_path):
    conn = connect(tmp_path)
    yield conn, cfg_for(generate_stay().patients)
    conn.close()


def get(conn, cfg, path, headers=PARENT):
    return make_client(conn, cfg).get(path, headers=headers)


def add_feeding(conn):
    for i, ml in enumerate((232, 248, 328)):
        at = f"2031-03-{29 + i}T18:00:00+00:00"
        conn.execute(
            "INSERT INTO intakes (patient_key, doc_id, at, total_ml, ml_per_kg, quote)"
            " VALUES ('twin_a',?,?,?,226.7,'q')", (f"d{i}", at, ml))
    conn.execute(
        "INSERT INTO idfs_scores (patient_key, doc_id, at, readiness, quality)"
        " VALUES ('twin_a','d2','2031-03-31T18:00:00+00:00',1,4)")
    conn.commit()


def add_notes(conn, n, key="twin_a"):
    for i in range(n):
        at = (NOW - timedelta(days=n - i)).isoformat()
        conn.execute(
            "INSERT INTO notes (patient_key, doc_id, written_at, type_label, text)"
            " VALUES (?,?,?,?,?)", (key, f"n{i:02d}", at, "Progress Notes", f"text {i}"))
    conn.commit()


def add_syncs(conn):
    for start, end in ((NOW - timedelta(hours=10), NOW - timedelta(hours=9)),
                       (NOW - timedelta(hours=4), NOW - timedelta(hours=3))):  # fmt: skip
        rid = runs.start_run(conn, "cron", start)
        runs.record_patient_result(conn, rid, "twin_a", runs.PatientResult("ok"))
        runs.finish_run(conn, rid, end)


def add_lab(conn, rid, name, val, at, seen, flag="N", code=None, lo=None, hi=None):
    conn.execute(
        "INSERT INTO labs (patient_key, resource_id, code, name, value, unit, flag, at,"
        " first_seen, ref_low, ref_high) VALUES ('twin_a',?,?,?,?,'mg/dL',?,?,?,?,?)",
        (rid, code or name, name, val, flag, at, seen, lo, hi))
    conn.commit()


# 1 ------------------------------------------------------------------------------------
def test_empty_twin_detail_has_no_reassurance(empty):
    conn, cfg = empty
    t = text_of(get(conn, cfg, "/patient/twin_a").text)
    assert "Nothing flagged" not in t
    assert "Nothing has been read from the notes yet." in t
    assert "No follow-up items read yet." in t


def test_twin_with_data_keeps_reassurance(empty):
    conn, cfg = empty
    add_feeding(conn)
    t = text_of(get(conn, cfg, "/patient/twin_a").text)
    assert "Nothing flagged. The care team is the authority." in t
    assert "Nothing has been read from the notes yet." not in t


# 2, 20 --------------------------------------------------------------------------------
def test_note_page_names_the_child_and_has_no_inline_style(db):
    conn, cfg = db
    doc = conn.execute("SELECT doc_id FROM notes WHERE patient_key='twin_a'").fetchone()[0]
    html = get(conn, cfg, f"/patient/twin_a/note/{doc}").text
    assert re.search(r'<span class="muted">\s*Twin A\s*</span>', html)
    assert "style=" not in html
    assert "pre-wrap" in rule(".note-text")


def test_note_prev_next_within_same_twin(empty):
    conn, cfg = empty
    add_notes(conn, 3)
    add_notes(conn, 2, key="twin_b")  # n00, n01 exist for twin_b too
    n = build_note(conn, "twin_a", "n01", cfg.timezone)
    assert (n.older_id, n.newer_id) == ("n00", "n02")
    assert build_note(conn, "twin_a", "n00").older_id == ""
    assert build_note(conn, "twin_a", "n02").newer_id == ""
    html = get(conn, cfg, "/patient/twin_a/note/n01").text
    assert 'href="/patient/twin_a/note/n00"' in html
    assert 'href="/patient/twin_a/note/n02"' in html
    first = get(conn, cfg, "/patient/twin_a/note/n00").text
    assert "/note/n01" in first and "Older note" not in first


# 3 ------------------------------------------------------------------------------------
def test_old_notes_fold_but_stay_in_dom(empty):
    conn, cfg = empty
    add_notes(conn, 10)
    html = get(conn, cfg, "/patient/twin_a").text
    head, _, folded = html.partition('<details class="explain older-notes"')
    assert folded
    assert "Show older notes (4)" in folded
    for i in range(9, 3, -1):  # newest six outside
        assert f'id="note-n{i:02d}"' in head
    for i in range(4):  # older four inside, anchors present
        assert f'id="note-n{i:02d}"' in folded
        assert f'id="note-n{i:02d}"' not in head
    assert "app.js" in html
    js = (Path(__file__).parents[2] / "src/nicu/web/static/app.js").read_text()
    assert "details" in js and "hash" in js
    assert ":target" in CSS


def test_few_notes_have_no_fold(empty):
    conn, cfg = empty
    add_notes(conn, 6)
    assert "older-notes" not in get(conn, cfg, "/patient/twin_a").text


# 4 ------------------------------------------------------------------------------------
def test_detail_brady_uses_labelled_marks(db):
    conn, cfg = db
    html = get(conn, cfg, "/patient/twin_a").text
    assert "Last 7 days, oldest first. Bar: count." in html
    assert "none_reported" not in html and "not_stated" not in html
    assert re.search(r"<title>(Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day: ", html)
    vm = build_detail(conn, cfg, "twin_a", NOW)
    assert vm.brady.marks and all(len(m) == 4 for m in vm.brady.marks)
    assert all(re.match(r"[A-Z][a-z]+day: ", m[3]) for m in vm.brady.marks)


# 5 ------------------------------------------------------------------------------------
def test_intake_strip_labelled_with_ml(empty):
    conn, cfg = empty
    add_feeding(conn)
    html = get(conn, cfg, "/patient/twin_a").text
    t = text_of(html)
    assert "Last 7 days with a stated total, oldest first: 232, 248, 328 mL" in t
    svg = re.search(r'id="feeds".*?<div class="strip">(<svg.*?</svg>)', html, re.DOTALL).group(1)
    for v in ("232", "248", "328"):
        assert f">{v}</text>" in svg
    assert "Wednesday: 232 mL" in svg or "Sunday: 232 mL" in svg or ": 232 mL" in svg


# 6, 7 ---------------------------------------------------------------------------------
def _review_first(conn, cfg):
    from nicu.derive import followups

    items = followups.visible(followups.compute(conn, "twin_a", cfg.timezone, NOW), NOW)
    c = make_client(conn, cfg)
    r = c.post(f"/patient/twin_a/followup/{items[0].dedupe_key}/review",
               headers={**PARENT, "HX-Request": "true"})
    return items[0], r.text


def test_reviewed_followup_order_and_contrast(db):
    conn, cfg = db
    item, html = _review_first(conn, cfg)
    t = text_of(html)
    assert re.search(re.escape(item.label) + r" - Reviewed by Parent 1, ", t)
    assert "opacity" not in rule(".followup-reviewed")
    assert "var(--color-muted)" in rule(".followup-reviewed")
    vm = build_detail(conn, cfg, "twin_a", NOW)
    done = next(f for f in vm.followups if f.reviewed)
    assert done.reviewed_at_text


def test_mark_reviewed_buttons_have_unique_names(db):
    conn, cfg = db
    html = get(conn, cfg, "/patient/twin_a").text
    names = re.findall(r'<button[^>]*aria-label="(Mark reviewed: [^"]+)"', html)
    assert names and len(names) == len(set(names))
    n_buttons = len(re.findall(r"<button[^>]*>Mark reviewed", html))
    assert n_buttons == len(names)


# 8 ------------------------------------------------------------------------------------
def test_link_targets_44px_and_source_on_own_line(empty):
    conn, cfg = empty
    add_note_followup(conn)
    for sel in (".followup a", ".note-item a"):
        body = rule(sel)
        assert "min-height: 44px" in body and "inline-flex" in body
    html = get(conn, cfg, "/patient/twin_a").text
    assert re.search(r'<p class="followup-link">\s*<a href="/patient/twin_a/note/d1">See source note', html)


def add_note_followup(conn):
    conn.execute(
        "INSERT INTO note_events (patient_key, doc_id, at, category, needs_followup, quote)"
        " VALUES ('twin_a','d1','2031-03-31T18:00:00+00:00','test_planned',1,?)",
        ("An ultrasound is planned for the head. " * 8,))
    conn.execute(
        "INSERT INTO notes (patient_key, doc_id, written_at, type_label, text)"
        " VALUES ('twin_a','d1','2031-03-31T18:00:00+00:00','Progress Notes','x')")
    conn.commit()


# 9 ------------------------------------------------------------------------------------
def test_quote_ask_line_and_lab_link(empty):
    conn, cfg = empty
    add_note_followup(conn)
    add_lab(conn, "r1", "Sodium", 150, "2031-03-31T15:00:00+00:00",
            "2031-03-31T15:30:00+00:00", flag="H")
    vm = build_detail(conn, cfg, "twin_a", NOW)
    note = next(f for f in vm.followups if f.source == "note")
    assert note.quote_text and len(note.quote_text) <= 141 and note.quote_text.endswith("…")
    assert note.ask_text == "Ask the care team about the planned test and when it will happen."
    lab = next(f for f in vm.followups if f.source == "lab")
    assert lab.ask_text and lab.quote_text == ""
    html = get(conn, cfg, "/patient/twin_a").text
    assert "From the note:" in html and "An ultrasound is planned" in html
    assert "<blockquote" in html
    assert 'href="#tests"' in html.split('id="followups"')[1].split('id="growth"')[0]
    assert "Ask the care team about the planned test" in html


def test_ask_text_defined_for_every_category():
    from nicu.derive import followups
    from nicu.web.views import ASK_TEXT

    for cat in (*followups.CATEGORY_LABELS, "lab_flag", "weight_down"):
        assert ASK_TEXT[cat].startswith("Ask the care team")


# 10 -----------------------------------------------------------------------------------
def test_chart_text_size_unit_and_baseline():
    from datetime import date

    svg = charts.line_chart([(date(2031, 3, 1), 1190.0), (date(2031, 3, 2), 1543.0)], unit="g")
    sizes = {float(s) for s in re.findall(r'font-size="([\d.]+)"', svg)}
    assert sizes and min(sizes) >= 12
    assert ">1,543 g<" in svg and ">1,190 g<" in svg


def test_detail_states_baseline_and_thousands(db):
    conn, cfg = db
    t = text_of(get(conn, cfg, "/patient/twin_a").text)
    assert re.search(r"Scale starts at [\d,.]+ g, not 0", t)
    assert re.search(r"Latest [\d]{1,3},\d{3} g on", t)


# 11 -----------------------------------------------------------------------------------
def test_sparse_twin_is_quiet_and_collapsed(empty):
    conn, cfg = empty
    html = get(conn, cfg, "/patient/twin_a").text
    t = text_of(html)
    assert 'class="weight-value is-empty"' in html
    assert t.count("No measurements yet") == 1
    assert "No data" not in html
    assert t.count("Nothing stated in the notes yet") == 1
    assert "Time in NICU" not in t  # an unstated stay adds nothing to the one-line status
    assert re.search(r"Day \d+ corrected age \d+ weeks? \d+ days?", t) and "Age:" not in t
    assert 'id="feeds"' not in html and 'id="tests"' not in html


def test_partial_data_collapses_only_empty_sections(empty):
    conn, cfg = empty
    add_feeding(conn)
    html = get(conn, cfg, "/patient/twin_a").text
    assert 'id="feeds"' in html
    assert "Nothing stated in the notes yet" in re.search(r'id="tests".*?</section>', html, re.DOTALL).group(0)


# 12, 19 -------------------------------------------------------------------------------
def test_jump_nav_and_brady_after_growth(db):
    conn, cfg = db
    html = get(conn, cfg, "/patient/twin_a").text
    nav = re.search(r'<nav aria-label="On this page">(.*?)</nav>', html, re.DOTALL).group(1)
    for anchor in ("followups", "growth", "brady", "feeds", "tests", "notes"):
        assert f'href="#{anchor}"' in nav
    order = [html.index(f'id="{s}"') for s in ("followups", "growth", "brady", "feeds", "tests", "notes")]
    assert order == sorted(order)
    assert "scroll-margin-top" not in rule(".panel")  # r5: scroll-padding-top alone sets the offset
    assert "Back to top" in html
    assert "min-height: 44px" in rule(".jump a")


# 13 -----------------------------------------------------------------------------------
def test_one_definition_of_new_result(empty):
    conn, cfg = empty
    add_lab(conn, "r1", "Sodium", 139, "2031-03-30T10:00:00+00:00", "2031-03-30T10:30:00+00:00")
    add_lab(conn, "r2", "Potassium", 4, "2031-03-31T10:00:00+00:00", "2031-03-31T21:00:00+00:00")
    add_syncs(conn)
    card = build_overview(conn, cfg, NOW).cards[0]
    assert card.new_results_text == "1 new since the last update"
    detail = build_detail(conn, cfg, "twin_a", NOW)
    assert sum(1 for x in detail.labs if x.is_new) == 1
    t = text_of(get(conn, cfg, "/").text)
    assert "1 new since the last update" in t and "last 24 hours" not in t


def test_no_new_results_wording(empty):
    conn, cfg = empty
    add_lab(conn, "r1", "Sodium", 139, "2031-03-30T10:00:00+00:00", "2031-03-30T10:30:00+00:00")
    add_syncs(conn)
    assert build_overview(conn, cfg, NOW).cards[0].new_results_text == "none new since the last update"
    assert build_overview(conn, cfg, NOW).cards[1].new_results_text == "not stated"


# 14 -----------------------------------------------------------------------------------
def test_lab_rows_grid_with_relative_time_and_sparkline_caption(empty):
    conn, cfg = empty
    for i, v in enumerate((6.4, 9.0, 14.2)):
        at = f"2031-03-{29 + i}T12:00:00+00:00"
        add_lab(conn, f"r{i}", "Bilirubin total", v, at, at, flag="H" if i == 2 else "N",
                code="bili", lo=0.2, hi=1.2)
    lab = build_detail(conn, cfg, "twin_a", NOW).labs[0]
    assert re.search(r"(h ago|today|yesterday|days? ago) · ", lab.when_text)
    assert lab.trend_caption == "last 3 values"
    assert lab.range_text == "normal range 0.2 to 1.2 mg/dL"
    html = get(conn, cfg, "/patient/twin_a").text
    assert 'class="lab-spark"' in html and "last 3 values" in html
    assert "grid" in rule(".lab")


# 16, 17 -------------------------------------------------------------------------------
def test_tags_are_lower_case(db):
    conn, cfg = db
    for path in ("/", "/patient/twin_a"):
        html = get(conn, cfg, path).text
        for tag in re.findall(r'<(?:span|a) class="tag[^"]*"[^>]*>([^<]+)<', html):
            assert tag == tag.lower(), tag


def test_no_idfs_explainer_on_detail(empty):
    conn, cfg = empty
    add_feeding(conn)
    t = text_of(get(conn, cfg, "/patient/twin_a").text)
    assert "what is this?" not in t and "readiness 1 to 5" not in t


# 18 -----------------------------------------------------------------------------------
def test_drive_weather_placeholder_hidden_and_refresh_inline(db):
    conn, cfg = db
    html = get(conn, cfg, "/patient/twin_a").text
    assert "Drive time and weather" not in html
    assert re.search(r'<div class="status-row">.*?Updated.*?<form.*?</div>', html, re.DOTALL)
    from nicu.web import views

    assert views.SHOW_DRIVE_WEATHER is False


def test_failed_state_shows_relative_time(empty):
    conn, cfg = empty
    ok = runs.start_run(conn, "manual", NOW - timedelta(hours=30))
    runs.record_patient_result(conn, ok, "twin_a", runs.PatientResult("ok"))
    runs.finish_run(conn, ok, NOW - timedelta(hours=30))
    bad = runs.start_run(conn, "manual", NOW - timedelta(hours=1))
    runs.record_patient_result(conn, bad, "twin_a", runs.PatientResult("failed"))
    runs.finish_run(conn, bad, NOW - timedelta(hours=1))
    t = text_of(get(conn, cfg, "/").text)
    assert re.search(r"Last successful update: yesterday · ", t)


def test_family_sees_no_review_or_refresh(db):
    conn, cfg = db
    t = get(conn, cfg, "/patient/twin_a", FAMILY).text
    assert "Mark reviewed" not in t and ">Refresh<" not in t
