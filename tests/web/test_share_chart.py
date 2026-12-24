# ruff: noqa: F811
"""The share by mouth, day by day (invented data only)."""
import re
from datetime import timedelta
from zoneinfo import ZoneInfo

from nicu.derive.pathhome import path_home
from nicu.web.charts import share_strip
from nicu.web.views import build_overview
from tests.web.test_audit_fixes import at
from tests.web.test_path_home import put, section
from tests.web.test_task7b import NOW, empty, get, text_of  # noqa: F401


def share(conn, days_ago, percent, period="24h"):
    """A note written at 2 PM `days_ago` days back: it covers the day before it."""
    put(conn, "oral_totals", doc_id=f"o{days_ago}{period}", at=at(-days_ago, 14), percent=percent,
        volume_ml=None, period=period, quote="x")


def days(conn, cfg):
    return [p for _, p in path_home(conn, "twin_a", cfg.timezone, NOW).share_days]


def chart(conn, cfg):
    m = re.search(r'<figure class="chart share".*?</figure>', section(conn, cfg)[1] or "", re.DOTALL)
    return m and m.group(0)


def test_starts_at_the_first_bottle_day_and_dates_the_day_covered(empty):
    conn, cfg = empty
    share(conn, 3, 0)
    share(conn, 2, 12)
    share(conn, 1, 22)
    found = path_home(conn, "twin_a", cfg.timezone, NOW).share_days
    assert [p for _, p in found] == [12, 22]
    assert (NOW.date() - found[0][0]).days in (3, 4)  # the day before the note's own day


def test_a_day_without_a_number_is_a_gap_and_never_zero(empty):
    conn, cfg = empty
    share(conn, 3, 12)
    share(conn, 1, 22)
    assert days(conn, cfg) == [12, None, 22]


def test_rolls_over_seven_days_and_leaves_shifts_out(empty):
    conn, cfg = empty
    for n in range(10, 0, -1):
        share(conn, n, 50 - n)
    share(conn, 1, 90, "shift")
    assert days(conn, cfg) == [43, 44, 45, 46, 47, 48, 49]


def test_one_day_keeps_the_text_and_two_draw_the_chart(empty):
    conn, cfg = empty
    conn.execute("INSERT INTO visits VALUES ('twin_a','d1',?,'nurse')", (at(-1, 14),))
    share(conn, 2, 12)
    assert chart(conn, cfg) is None and "12%" in section(conn, cfg)[1]
    share(conn, 1, 30)
    fig = chart(conn, cfg)
    assert "12%" in fig and "30%" in fig and "100%" in fig
    assert "by day:" not in section(conn, cfg)[1]


def test_bars_use_one_fixed_scale(empty):
    def tops(marks):
        return [float(h) for h in re.findall(r'<rect[^>]*height="([\d.]+)"', share_strip(marks))]
    low = tops([("Mon", 10.0, "a"), ("Tue", 20.0, "b")])
    high = tops([("Mon", 10.0, "a"), ("Tue", 100.0, "b")])
    assert low[0] == high[0] and high[1] == 10 * high[0]
    assert "\u2013" in share_strip([("Mon", None, "Mon: not in the notes")])


def test_overview_row_compares_with_the_first_day_then_a_week_earlier(empty):
    conn, cfg = empty
    put(conn, "intakes", doc_id="i", at=at(-1, 14), total_ml=320, ml_per_kg=150)

    def row():
        return build_overview(conn, cfg, NOW).cards[0].feeding_row_text
    share(conn, 1, 30)
    assert "by mouth" not in row()  # the tile already says it; there is nothing to compare with
    share(conn, 3, 12)
    first = path_home(conn, "twin_a", cfg.timezone, NOW).share_days[0][0]
    newest = path_home(conn, "twin_a", cfg.timezone, NOW).share_days[-1][0]
    assert row().startswith(f"30% by mouth {newest:%a}, up from 12% {first:%a}")
    share(conn, 8, 45)
    assert row().startswith(f"30% by mouth {newest:%a}, down from 45% a week earlier")
    assert 'class="strip share' in get(conn, cfg, "/").text
    assert "up from" not in text_of(get(conn, cfg, "/patient/twin_b").text)


def test_an_old_share_is_not_shown_as_current_on_the_overview(empty):
    conn, cfg = empty
    share(conn, 6, 12)
    share(conn, 5, 30)
    assert "by mouth" not in build_overview(conn, cfg, NOW).cards[0].feeding_row_text


def rolling(conn, when, percent, quote="Nippled 9% in 12 hours, and 7% in the past 24 hours."):
    put(conn, "oral_totals", doc_id="r", at=when, percent=percent, period="24h", quote=quote)


def test_the_past_24_hours_of_a_night_note_belong_to_the_day_just_ended(empty):
    conn, cfg = empty
    rolling(conn, at(-1, 1, 20), 7)
    share(conn, 0, 30)
    today = NOW.astimezone(ZoneInfo(cfg.timezone)).date()
    found = path_home(conn, "twin_a", cfg.timezone, NOW).share_days
    assert found == [(today - timedelta(days=2), 7), (today - timedelta(days=1), 30)]


def test_a_seven_to_seven_total_keeps_its_own_day(empty):
    conn, cfg = empty
    rolling(conn, at(-1, 1, 20), 7, quote="%PO past 24hr Average (7A-7A): 7 %")
    share(conn, 0, 30)
    found = path_home(conn, "twin_a", cfg.timezone, NOW).share_days
    assert found[0][0] == NOW.astimezone(ZoneInfo(cfg.timezone)).date() - timedelta(days=3)


def test_a_night_note_share_never_stands_beside_the_day_before(empty):
    conn, cfg = empty
    put(conn, "intakes", doc_id="i", at=at(-1, 14), total_ml=320, ml_per_kg=150)  # covers two days ago
    rolling(conn, at(0, 1, 20), 7)  # covers yesterday
    assert build_overview(conn, cfg, NOW).cards[0].feed_tile_oral == ""
