from datetime import date

from nicu.config import PatientConfig
from nicu.derive.age import age_info

P = PatientConfig("a", "Twin A", date(2026, 1, 10), 32, 5)
LA = "America/Los_Angeles"


def test_birth_day_is_day_zero():
    a = age_info(P, None, date(2026, 1, 10))
    assert a.day_of_life == 0
    assert (a.corrected_weeks, a.corrected_days) == (32, 5)


def test_corrected_age_carries_days_into_weeks():
    a = age_info(P, None, date(2026, 1, 29))  # day 19
    assert a.day_of_life == 19
    assert (a.corrected_weeks, a.corrected_days) == (35, 3)


def test_no_stay_gives_none():
    assert age_info(P, None, date(2026, 1, 20)).stay_days is None


def test_stay_days_use_local_time():
    # 2026-01-10T03:00Z is Jan 9 locally; today Jan 20 -> 11 days
    stay = {"admitted_at": "2026-01-10T03:00:00Z", "discharged_at": None}
    assert age_info(P, stay, date(2026, 1, 20), tz=LA).stay_days == 11


def test_override_wins():
    stay = {"admitted_at": "2026-01-10T03:00:00Z", "discharged_at": None}
    a = age_info(P, stay, date(2026, 1, 20), stay_override=date(2026, 1, 15), tz=LA)
    assert a.stay_days == 5


def test_override_without_stay():
    assert age_info(P, None, date(2026, 1, 20), stay_override=date(2026, 1, 18)).stay_days == 2


def test_discharged_stay_stops_counting():
    stay = {"admitted_at": "2026-01-10T20:00:00Z", "discharged_at": "2026-01-14T18:00:00Z"}
    assert age_info(P, stay, date(2026, 3, 1), tz=LA).stay_days == 4


def test_stay_missing_admitted_at():
    assert age_info(P, {"admitted_at": None, "discharged_at": None}, date(2026, 1, 20)).stay_days is None
