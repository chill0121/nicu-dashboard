# ruff: noqa: F811
"""Data-freshness fixes from the 2026-12-22 review (invented data only)."""

from datetime import timedelta

from nicu.derive import followups
from nicu.store import runs
from nicu.web.views import build_detail, build_overview, build_status
from tests.web.test_task7b import NOW, add_lab, empty, get, text_of  # noqa: F401


def add_weight(conn, value, at, source="api"):
    conn.execute(
        "INSERT INTO measurements (patient_key, kind, value, unit, at, source)"
        " VALUES ('twin_a','weight_g',?,'g',?,?)", (value, at.isoformat(), source))
    conn.commit()


def add_intake(conn, at):
    conn.execute(
        "INSERT INTO intakes (patient_key, doc_id, at, total_ml, ml_per_kg, quote)"
        " VALUES ('twin_a','d1',?,328,150.2,'q')", (at.isoformat(),))
    conn.commit()


def run(conn, at, **statuses):
    rid = runs.start_run(conn, "pipeline", at)
    for key, status in statuses.items():
        runs.record_patient_result(conn, rid, key, runs.PatientResult(status))
    runs.finish_run(conn, rid, at)


def test_weight_shows_when_it_was_charted(empty):
    conn, cfg = empty
    add_weight(conn, 1500, NOW - timedelta(days=1))
    c = build_overview(conn, cfg, NOW).cards[0]
    assert c.weight_when_text.startswith("weighed yesterday")
    assert c.weight_when_text in text_of(get(conn, cfg, "/").text)
    assert c.weight_when_text in text_of(get(conn, cfg, "/patient/twin_a").text)


def test_weight_known_only_from_a_note_does_not_claim_a_weigh_in_time(empty):
    conn, cfg = empty
    add_weight(conn, 1500, NOW - timedelta(days=1), "note")
    c = build_overview(conn, cfg, NOW).cards[0]
    assert c.weight_when_text.startswith("in a note yesterday")


def test_intake_says_which_hours_it_covers(empty):
    conn, cfg = empty
    add_intake(conn, NOW - timedelta(hours=27))
    c = build_overview(conn, cfg, NOW).cards[0]
    assert c.feed_tile_sub.startswith("24 h to 7 AM ")
    for path in ("/", "/patient/twin_a"):
        assert "in the last 24 h" not in text_of(get(conn, cfg, path).text)


def test_intake_older_than_36_hours_is_called_older(empty):
    conn, cfg = empty
    add_intake(conn, NOW - timedelta(hours=60))
    c = build_overview(conn, cfg, NOW).cards[0]
    assert c.feed_tile_sub.startswith("24 h to 7 AM ") and "older note" in c.feed_tile_sub


def test_feeding_tile_shows_the_average_per_feed_beside_the_24_h_total(empty):
    conn, cfg = empty
    add_intake(conn, NOW - timedelta(hours=3))
    total = conn.execute("SELECT total_ml FROM intakes").fetchone()[0]
    c = build_overview(conn, cfg, NOW).cards[0]
    assert c.feed_tile_per_feed == f"about {round(total / 8)} mL per feed"  # every 3 hours unless ordered otherwise
    for path in ("/", "/patient/twin_a"):
        assert c.feed_tile_per_feed in text_of(get(conn, cfg, path).text)


def test_average_per_feed_follows_the_ordered_interval(empty):
    conn, cfg = empty
    add_intake(conn, NOW - timedelta(hours=3))
    total = conn.execute("SELECT total_ml FROM intakes").fetchone()[0]
    conn.execute("INSERT INTO feeding_orders (patient_key, doc_id, at, volume_ml, interval_hours)"
                 " VALUES ('twin_a','o1',?,40,4)", ((NOW - timedelta(hours=5)).isoformat(),))
    conn.commit()
    assert build_overview(conn, cfg, NOW).cards[0].feed_tile_per_feed == f"about {round(total / 6)} mL per feed"


def test_no_average_per_feed_without_a_24_h_total(empty):
    conn, cfg = empty
    assert build_overview(conn, cfg, NOW).cards[0].feed_tile_per_feed == ""


def test_partial_run_names_only_the_twin_that_was_missed(empty):
    conn, cfg = empty
    run(conn, NOW - timedelta(hours=5), twin_a="ok", twin_b="ok")
    run(conn, NOW - timedelta(hours=1), twin_a="ok", twin_b="error")
    st = build_status(conn, cfg, NOW)
    label = cfg.patients[1].label
    assert st.run_state == "partial" and st.updated_at_text.startswith("1 h ago")
    assert [b[0] for b in st.behind] == [label] and st.behind[0][1].startswith("5 h ago")
    t = text_of(get(conn, cfg, "/").text)
    assert "Update failed" not in t and "Updated 1 h ago" in t
    assert f"{label} was not updated" in t


def test_partial_run_with_a_twin_never_updated(empty):
    conn, cfg = empty
    run(conn, NOW - timedelta(hours=1), twin_a="ok", twin_b="error")
    assert build_status(conn, cfg, NOW).behind == ((cfg.patients[1].label, "never"),)


def test_nobody_is_behind_after_a_full_run(empty):
    conn, cfg = empty
    run(conn, NOW - timedelta(hours=5), twin_a="ok", twin_b="error")
    run(conn, NOW - timedelta(hours=1), twin_a="ok", twin_b="ok")
    st = build_status(conn, cfg, NOW)
    assert st.run_state == "ok" and st.behind == ()


def test_result_stays_new_for_24_hours_however_many_syncs_ran(empty):
    conn, cfg = empty
    seen = (NOW - timedelta(hours=20)).isoformat()
    add_lab(conn, "r1", "Glucose", 80, seen, seen)
    for h in (12, 8, 4, 1):
        run(conn, NOW - timedelta(hours=h), twin_a="ok", twin_b="ok")
    assert build_overview(conn, cfg, NOW).cards[0].new_results_text == "1 new in the last 24 h"
    later = NOW + timedelta(hours=5)
    assert build_overview(conn, cfg, later).cards[0].new_results_text == "none new in the last 24 h"


def test_reviewed_dated_item_shows_its_date_and_quote(empty):
    conn, cfg = empty
    due = NOW + timedelta(days=5)
    quote = f"Eye exam booked for {due.month}/{due.day}"
    conn.execute(
        "INSERT INTO note_events (patient_key, doc_id, at, category, needs_followup, quote)"
        " VALUES ('twin_a','d1',?,'test_planned',1,?)", (NOW.isoformat(), quote))
    (item,) = followups.compute(conn, "twin_a", cfg.timezone, NOW)
    followups.mark_reviewed(conn, item.dedupe_key, "twin_a", "Parent 1", NOW)
    later = NOW + timedelta(days=4)
    (vm,) = build_detail(conn, cfg, "twin_a", later).followups
    assert vm.reviewed and vm.due_text == f"{due:%b} {due.day}"
    html = text_of(get(conn, cfg, "/patient/twin_a").text)
    assert quote in html and f"Date: {vm.due_text}" in html


def test_open_items_come_before_reviewed_ones(empty):
    conn, cfg = empty
    due = NOW + timedelta(days=5)
    for doc, hours, quote in (("d1", 30, "Hearing test pending"),
                              ("d2", 1, f"Eye exam booked for {due.month}/{due.day}")):
        conn.execute(
            "INSERT INTO note_events (patient_key, doc_id, at, category, needs_followup, quote)"
            " VALUES ('twin_a',?,?,'test_planned',1,?)",
            (doc, (NOW - timedelta(hours=hours)).isoformat(), quote))
    newest = followups.compute(conn, "twin_a", cfg.timezone, NOW)[0]
    followups.mark_reviewed(conn, newest.dedupe_key, "twin_a", "Parent 1", NOW)
    assert [f.reviewed for f in build_detail(conn, cfg, "twin_a", NOW).followups] == [False, True]
