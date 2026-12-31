# ruff: noqa: F811
"""Every overview number says which hours, day or note it is from (2026-12-23; invented data)."""
from datetime import timedelta

from nicu.derive.timeutil import today as local_today
from nicu.web.views import build_overview
from tests.web.test_audit_fixes import at, note
from tests.web.test_path_home import put
from tests.web.test_task7b import NOW, empty, get, text_of  # noqa: F401


def card(conn, cfg):
    return build_overview(conn, cfg, NOW).cards[0]


def page(conn, cfg):
    return " ".join(text_of(get(conn, cfg, "/").text).split())


def intake(conn, when, doc="i", percent=None, pct_at=None, period="24h"):
    put(conn, "intakes", doc_id=doc, at=when, total_ml=320, ml_per_kg=151.5)
    if percent is not None:
        put(conn, "oral_totals", doc_id=doc, at=pct_at or when, percent=percent, period=period, quote="x")


def weigh(conn, value, when, kind="weight_g", source="api"):
    conn.execute("INSERT INTO measurements (patient_key, kind, value, at, source) VALUES ('twin_a',?,?,?,?)",
                 (kind, value, when, source))
    conn.commit()


def test_the_latest_bottle_names_its_note_time(empty):
    conn, cfg = empty
    intake(conn, at(0, 0, 30))
    put(conn, "feeds", doc_id="s", at=at(0, 1, 5), volume_ml=17, route="bottle", quote="Bottle 17 mL")
    assert card(conn, cfg).feed_tile_bottles == "Latest bottle 17 mL \u00b7 note today 1:05 AM"
    assert "Latest bottle 17 mL \u00b7 note today 1:05 AM" in page(conn, cfg)


def test_a_bottle_without_a_day_total_is_timed_too(empty):
    conn, cfg = empty
    put(conn, "feeds", doc_id="s", at=at(-1, 22, 5), volume_ml=17, route="bottle", quote="Bottle 17 mL")
    c = card(conn, cfg)
    assert (c.feed_tile_value, c.feed_tile_sub) == ("17 mL", "latest bottle \u00b7 note yesterday 10:05 PM")


def test_share_by_mouth_stands_beside_the_total_it_belongs_to(empty):
    conn, cfg = empty
    intake(conn, at(-1, 14), percent=29.7)
    assert card(conn, cfg).feed_tile_oral == "30% by mouth"
    assert "Taken by mouth 30%" in page(conn, cfg)


def test_share_of_another_day_or_one_shift_is_left_out(empty):
    conn, cfg = empty
    intake(conn, at(-1, 14), percent=29.7, pct_at=at(-3, 14))
    assert card(conn, cfg).feed_tile_oral == ""
    conn.execute("DELETE FROM oral_totals")
    put(conn, "oral_totals", doc_id="n", at=at(-1, 14), percent=40, period="shift", quote="x")
    assert card(conn, cfg).feed_tile_oral == ""


def test_rounding_never_claims_all_or_nothing(empty):
    conn, cfg = empty
    intake(conn, at(-1, 14), percent=99.6)
    assert card(conn, cfg).feed_tile_oral == "99.6% by mouth"


def test_ml_per_kg_is_not_on_the_tile(empty):
    conn, cfg = empty
    intake(conn, at(-1, 14))
    assert "mL/kg" not in card(conn, cfg).feed_tile_sub
    assert "151.5 mL/kg/day" in text_of(get(conn, cfg, "/patient/twin_a").text)


def test_weight_change_names_the_day_it_counts_from(empty):
    conn, cfg = empty
    weigh(conn, 1500, at(-3, 6))
    weigh(conn, 1523, at(-1, 6))
    since = f"{local_today(NOW, cfg.timezone) - timedelta(days=3):%a}"
    c = card(conn, cfg)
    assert (c.weight_delta_since, c.weight_delta_words) == (f"since {since}", f"up 23 g since {since}")
    assert f"since {since}" in page(conn, cfg)


def test_an_older_earlier_weight_is_dated(empty):
    conn, cfg = empty
    weigh(conn, 1500, at(-9, 6))
    weigh(conn, 1523, at(-1, 6))
    d = local_today(NOW, cfg.timezone) - timedelta(days=9)
    assert card(conn, cfg).weight_delta_since == f"since {d:%b} {d.day}"


def brady_note(conn, doc, when, role="physician_neonatology", count=2):
    note(conn, doc, when, role)
    put(conn, "brady_events", doc_id=doc, at=when, count=count, count_stated=1, kind="current",
        stimulation="none", quote=f"{count} events")


def test_brady_count_says_today_under_a_plain_label(empty):
    conn, cfg = empty
    brady_note(conn, "n", at(0, 1))
    c = card(conn, cfg)
    assert (c.brady_value, c.brady_sub) == ("2 events", "today")
    html = get(conn, cfg, "/").text
    assert "<dt>Bradys" in html and "Brady today" not in html


def test_no_count_today_gives_the_last_event(empty):
    conn, cfg = empty
    brady_note(conn, "n", at(-3, 9))
    c = card(conn, cfg)
    assert c.brady_value == "No count in today's notes" and c.brady_sub == "last event: 3 days ago"


def test_brady_row_previews_the_week(empty):
    conn, cfg = empty
    brady_note(conn, "n", at(-3, 9))
    assert "Bradycardia tracker Last 7 days: 2 events." in page(conn, cfg)


def test_feeding_row_adds_the_order_and_scores(empty):
    conn, cfg = empty
    intake(conn, at(-1, 14))
    put(conn, "feeding_orders", doc_id="o", at=at(-1, 14, 20), volume_ml=40, duration_min=45, route="tube")
    put(conn, "idfs_scores", doc_id="s", at=at(-1, 11), readiness=2, quality=3)
    d = local_today(NOW, cfg.timezone) - timedelta(days=1)
    row = card(conn, cfg).feeding_row_text
    assert row == ("ordered 40 mL over 45 min, tube (note yesterday 2:20 PM); "
                   f"feeding scores: readiness 2, quality 3 ({d:%b} {d.day})")
    assert row in page(conn, cfg)


def test_growth_row_dates_length_and_head(empty):
    conn, cfg = empty
    today = local_today(NOW, cfg.timezone)
    a, b = today - timedelta(days=2), today - timedelta(days=9)
    weigh(conn, 41, at(-2, 6), "length_cm")
    weigh(conn, 29, at(-2, 6), "head_cm")
    assert card(conn, cfg).growth_row_text == f"length 41 cm, head 29 cm \u00b7 {a:%b} {a.day}"
    conn.execute("DELETE FROM measurements WHERE kind='head_cm'")
    weigh(conn, 28, at(-9, 6), "head_cm")
    assert card(conn, cfg).growth_row_text == (
        f"length 41 cm ({a:%b} {a.day}), head 28 cm ({b:%b} {b.day})")


def test_visit_and_breathing_rows_are_timed(empty):
    conn, cfg = empty
    note(conn, "n", at(0, 1, 5), "nurse")
    put(conn, "resp_support", doc_id="n", at=at(0, 1, 5), mode="room_air")
    t = page(conn, cfg)
    assert "Who visited Last: Nurse, today 1:05 AM" in t
    assert "Respiratory support room air \u00b7 note today 1:05 AM" in t


def test_banner_names_the_first_item(empty):
    conn, cfg = empty
    for i, name in enumerate(("Sodium", "Potassium")):
        conn.execute("INSERT INTO labs (patient_key, resource_id, name, value, flag, at) VALUES ('twin_a',?,?,1,'L',?)",
                     (f"l{i}", name, at(-1 - i, 5)))
    conn.commit()
    c = card(conn, cfg)
    assert len(c.followups) == 2
    assert f"To follow up on Twin A: {c.followups[0].label}, +1 more" in page(conn, cfg)
