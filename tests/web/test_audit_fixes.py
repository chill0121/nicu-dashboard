# ruff: noqa: F811
"""Audit against the notes, 2026-12-23: intake days, overnight bradys, repeated events (invented data)."""
from datetime import timedelta
from zoneinfo import ZoneInfo

from nicu.derive.timeutil import today as local_today
from nicu.web.views import build_detail, build_overview
from tests.web.test_path_home import put, section
from tests.web.test_task7b import NOW, empty, text_of  # noqa: F401

TZ = "America/Los_Angeles"


def at(day_offset, hour, minute=0):
    d = NOW.astimezone(ZoneInfo(TZ)) + timedelta(days=day_offset)
    return d.replace(hour=hour, minute=minute, second=0, microsecond=0).isoformat()


def note(conn, doc, when, role, text=""):
    conn.execute("INSERT INTO notes (patient_key, doc_id, written_at, status, text) VALUES ('twin_a',?,?,'ok',?)",
                 (doc, when, text))
    conn.execute("INSERT INTO visits VALUES ('twin_a',?,?,?)", (doc, when, role))


def test_intake_is_shown_on_the_day_it_covers(empty):
    conn, cfg = empty
    put(conn, "intakes", doc_id="i", at=at(-1, 14), total_ml=311)
    f = build_detail(conn, cfg, "twin_a", NOW).feeding
    covered = local_today(NOW, cfg.timezone) - timedelta(days=2)
    assert f.intake_series == [(covered, 311)]
    assert f.intake_marks[0][0] == f"{covered:%a}" and "7 AM" in f.intake_caption
    end = covered + timedelta(days=1)
    assert f"24 h to 7 AM {end:%a}" in build_overview(conn, cfg, NOW).cards[0].feed_tile_sub


def test_a_night_shift_count_says_so(empty):
    conn, cfg = empty
    note(conn, "n", at(0, 5, 30), "nurse")
    put(conn, "brady_events", doc_id="n", at=at(0, 5, 30), count=2, count_stated=1, kind="current",
        stimulation="none", quote="2 events")
    c = build_overview(conn, cfg, NOW).cards[0]
    assert (c.brady_value, c.brady_sub) == ("2 events", "overnight shift, 7 PM to 7 AM")
    assert "2 events, overnight shift" in build_detail(conn, cfg, "twin_a", NOW).brady.text


def test_a_count_from_another_note_is_not_called_overnight(empty):
    conn, cfg = empty
    note(conn, "n", at(0, 5, 30), "physician_neonatology")
    put(conn, "brady_events", doc_id="n", at=at(0, 5, 30), count=2, count_stated=1, kind="current",
        stimulation="none", quote="2 events")
    assert "overnight" not in build_overview(conn, cfg, NOW).cards[0].brady_sub


def event(conn, doc, when, role, quote, category="other", text=None):
    note(conn, doc, when, role, quote if text is None else text)
    put(conn, "note_events", doc_id=doc, at=when, category=category, quote=quote, needs_followup=0)


def test_a_line_repeated_from_an_earlier_note_is_not_the_latest_event(empty):
    conn, cfg = empty
    event(conn, "a", at(-3, 9), "physician_neonatology", "Hearing test planned for 9/9")
    event(conn, "b", at(-2, 9), "dietitian", "Vitamin dose changed")
    event(conn, "c", at(-1, 9), "physician_neonatology", "Hearing test planned for 9/9")
    assert build_overview(conn, cfg, NOW).cards[0].notable_text.startswith("Vitamin dose changed")


def test_a_diagnosis_its_author_no_longer_mentions_is_not_the_latest_event(empty):
    conn, cfg = empty
    event(conn, "a", at(-3, 9), "dietitian", "Vitamin dose changed")
    event(conn, "b", at(-2, 9), "physical_therapy", "Mild stiff neck", "new_diagnosis")
    note(conn, "c", at(-1, 9), "physical_therapy", "Neck moves freely")
    assert build_overview(conn, cfg, NOW).cards[0].notable_text.startswith("Vitamin dose changed")


def test_the_order_shows_the_doctors_newer_feed_length(empty):
    conn, cfg = empty
    day = local_today(NOW, cfg.timezone) - timedelta(days=1)
    note(conn, "o", at(-1, 9), "physician_neonatology", f"- Feeds over 45 min on {day.month}/{day.day}")
    put(conn, "feeding_orders", doc_id="o", at=at(-1, 9), volume_ml=33, duration_min=70, route="tube")
    text = build_detail(conn, cfg, "twin_a", NOW).feeding.order_text
    assert f"33 mL over 45 min (plan {day:%b} {day.day}; the order still says 70)" in text


def test_the_night_nurses_bottles_stay_visible_beside_a_later_one(empty):
    conn, cfg = empty
    put(conn, "feeds", doc_id="n", at=at(0, 5, 30), volume_ml=12, route="not_stated", quote="Nippled 26, 33, & 12 mls")
    put(conn, "feeds", doc_id="s", at=at(0, 9, 5), volume_ml=17, route="not_stated", quote="Bottle 17 mL")
    rows = section(conn, cfg)[1]
    assert "71 mL" in rows and "26, 33, 12" in rows and "17 mL" in rows


def test_percent_by_mouth_names_its_hours_only_when_the_note_does(empty):
    conn, cfg = empty
    day = local_today(NOW, cfg.timezone)
    put(conn, "care_status", doc_id="p", at=at(0, 1), kind="crib", value="open_crib")
    put(conn, "feeds", doc_id="p", at=at(0, 1), volume_ml=9, route="bottle")
    put(conn, "oral_totals", doc_id="p", at=at(0, 1), percent=21, period="24h", quote="21% in the past 24 hours")
    assert "24 h total" in section(conn, cfg)[1]
    put(conn, "oral_totals", doc_id="q", at=at(0, 2), percent=23, period="24h", quote="%PO average (7A-7A): 23 %")
    assert f"24 h to 7 AM {day - timedelta(days=1):%a}" in section(conn, cfg)[1]


def test_a_plan_to_carry_on_is_not_an_event(empty):
    conn, cfg = empty
    event(conn, "a", at(-2, 9), "dietitian", "Vitamin dose changed")
    event(conn, "b", at(-1, 9), "physician_neonatology", "- Continue vitamins, changed on 9/9")
    assert build_overview(conn, cfg, NOW).cards[0].notable_text.startswith("Vitamin dose changed")


def test_bottles_written_as_percentages_are_shown_as_worked_out(empty):
    conn, cfg = empty
    put(conn, "feeding_orders", doc_id="o", at=at(-1, 9), volume_ml=40, route="tube")
    note(conn, "n", at(0, 5, 30), "nurse", "PO attempts x 3; intake of 50%, 25%, & 80%.")
    words = "about 62 mL (50%, 25%, 80% of 40 mL feeds)"
    assert build_overview(conn, cfg, NOW).cards[0].feeding_text.count(f"bottles {words}") == 1
    put(conn, "feeds", doc_id="s", at=at(0, 9, 5), volume_ml=17, route="not_stated", quote="Bottle 17 mL")
    assert f"the shift before {words}" in text_of(section(conn, cfg)[1])
