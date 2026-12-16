from datetime import UTC, date, datetime

from nicu.derive.timeutil import local_day, today

LA = "America/Los_Angeles"


def test_utc_timestamp_on_previous_local_day():
    assert local_day("2026-06-02T03:30:00Z", LA) == date(2026, 6, 1)


def test_same_day():
    assert local_day("2026-06-02T20:00:00Z", LA) == date(2026, 6, 2)


def test_dst_spring_forward_day_boundaries():
    # 2026-03-08: PST -> PDT at 10:00Z. Local midnight is 08:00Z.
    assert local_day("2026-03-08T07:59:00Z", LA) == date(2026, 3, 7)
    assert local_day("2026-03-08T08:00:00Z", LA) == date(2026, 3, 8)
    assert local_day("2026-03-09T06:59:00Z", LA) == date(2026, 3, 8)  # 23-hour day
    assert local_day("2026-03-09T07:00:00Z", LA) == date(2026, 3, 9)


def test_dst_fall_back_day_boundaries():
    # 2026-11-01: PDT -> PST at 09:00Z. Local midnight is 07:00Z; day is 25h.
    assert local_day("2026-11-01T06:59:00Z", LA) == date(2026, 10, 31)
    assert local_day("2026-11-01T07:00:00Z", LA) == date(2026, 11, 1)
    assert local_day("2026-11-02T07:59:00Z", LA) == date(2026, 11, 1)
    assert local_day("2026-11-02T08:00:00Z", LA) == date(2026, 11, 2)


def test_today_uses_zone():
    now = datetime(2026, 6, 2, 3, 0, tzinfo=UTC)
    assert today(now, LA) == date(2026, 6, 1)
