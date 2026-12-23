"""INTERGROWTH-21st preterm postnatal standards, checked against cells of the published tables."""

from datetime import date

import pytest

from nicu.config import PatientConfig
from nicu.derive.growth import Point, gain_g_per_kg_day
from nicu.derive.growthstd import bands, percentile


@pytest.mark.parametrize("kind,sex,week,want", [
    ("weight_g", "male", 36, (2060, 2500, 3020)),
    ("weight_g", "male", 28, (640, 830, 1070)),
    ("length_cm", "male", 36, (44.1, 46.5, 49.0)),
    ("head_cm", "male", 36, (31.3, 32.7, 34.0)),
    ("head_cm", "male", 64, (41.5, 43.0, 44.5)),
])
def test_matches_the_published_tables(kind, sex, week, want):
    p = PatientConfig("t", "T", date(2031, 1, 1), week, 0, sex)
    [(day, *got)] = bands(p, kind, date(2031, 1, 1), date(2031, 1, 1))
    assert day == date(2031, 1, 1)
    assert got == pytest.approx(want, abs=6 if kind == "weight_g" else 0.06)


def test_girls_are_lighter_than_boys():
    d = date(2031, 1, 1)
    boy, girl = (bands(PatientConfig("t", "T", d, 34, 0, s), "weight_g", d, d)[0] for s in ("male", "female"))
    assert all(g < b for g, b in zip(girl[1:], boy[1:], strict=True))


def test_one_band_per_day_by_corrected_age_and_only_where_the_standard_applies():
    p = PatientConfig("t", "T", date(2031, 1, 1), 26, 5, "male")
    got = bands(p, "weight_g", date(2031, 1, 1), date(2031, 1, 5))
    assert [b[0].day for b in got] == [3, 4, 5]  # it starts at 27 weeks 0 days
    old = PatientConfig("t", "T", date(2030, 1, 1), 32, 0, "male")
    assert bands(old, "weight_g", date(2031, 1, 1), date(2031, 1, 5)) == []


def test_no_sex_in_the_config_means_no_bands():
    d = date(2031, 1, 1)
    assert bands(PatientConfig("t", "T", d, 34, 0), "weight_g", d, d) == []


def pt(day, grams):
    return Point(grams, f"2031-01-{day:02d}T14:00:00+00:00", "api")


def test_gain_per_kg_uses_the_last_week():
    pts = [pt(1, 1500), pt(8, 2000), pt(11, 2060), pt(15, 2140)]
    assert gain_g_per_kg_day(pts) == pytest.approx(140 / 2.070 / 7, abs=0.01)


def test_gain_needs_weights_at_least_five_days_apart():
    assert gain_g_per_kg_day([pt(1, 2000), pt(5, 2100)]) is None
    assert gain_g_per_kg_day([pt(1, 2000), pt(14, 2100)]) is None  # nothing else in the last week
    assert gain_g_per_kg_day([]) is None


def test_percentile_of_a_measurement():
    d = date(2031, 1, 1)
    p = PatientConfig("t", "T", d, 36, 0, "male")
    for kind, value, want in (("weight_g", 2500, 50), ("weight_g", 3310, 97), ("length_cm", 43.1, 3), ("head_cm", 34.0, 90)):
        assert percentile(p, kind, value, d) == pytest.approx(want, abs=1)
    assert percentile(PatientConfig("t", "T", d, 36, 0), "weight_g", 2500, d) is None
    assert percentile(PatientConfig("t", "T", d, 24, 0, "male"), "weight_g", 600, d) is None
