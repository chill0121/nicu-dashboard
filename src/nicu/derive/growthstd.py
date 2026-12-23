"""INTERGROWTH-21st international postnatal growth standards for preterm infants.

Formulas as published: Villar J, et al. Lancet Glob Health 2015;3:e681-91. They give the median and
spread by postmenstrual age (27 to 64 weeks) and sex, and reproduce every cell of the published
centile tables to within rounding. The NICU charts on Fenton, whose data its author shares only on
request, so percentiles here can differ from the care team's.
"""

import math
from datetime import date, timedelta
from statistics import NormalDist

from nicu.config import PatientConfig

NAME = "INTERGROWTH-21st"
MIN_DAYS, MAX_DAYS = 27 * 7, 64 * 7  # postmenstrual age the standard covers
_Z90 = 1.2815515655446004

Band = tuple[date, float, float, float]  # day, 10th, 50th and 90th percentile


def _spread(kind: str, weeks: float, male: int) -> tuple[float, float, bool]:
    """(median, SD, whether both are of the logarithm)."""
    x = weeks
    if kind == "weight_g":  # of kilograms
        return (2.591277 - 0.01155 * math.sqrt(x) - 2201.705 / x**2 + 0.0911639 * male,
                0.1470258 + 505.92394 / x**2 - 140.0576 / x**2 * math.log(x), True)
    if kind == "length_cm":
        return (4.136244 - 547.0018 / x**2 + 0.0026066 * x + 0.0314961 * male,
                0.050489 + 310.44761 / x**2 - 90.0742 / x**2 * math.log(x), True)
    if kind == "head_cm":
        return (55.53617 - 852.0059 / x + 0.7957903 * male,
                3.0582292 + 3910.05 / x**2 - 180.5625 / x, False)
    raise ValueError(kind)


def _centiles(kind: str, weeks: float, male: int) -> tuple[float, float, float]:
    mu, sd, logged = _spread(kind, weeks, male)
    vals = (mu + z * sd for z in (-_Z90, 0, _Z90))
    scale = 1000 if kind == "weight_g" else 1
    return tuple(scale * math.exp(v) if logged else v for v in vals)


def _age_days(patient: PatientConfig, day: date) -> int:
    return patient.ga_weeks * 7 + patient.ga_days + (day - patient.birth_date).days


def percentile(patient: PatientConfig, kind: str, value: float, day: date) -> float | None:
    """Where a measurement sits, 0 to 100; None without a sex or outside the ages covered."""
    age = _age_days(patient, day)
    if not patient.sex or not MIN_DAYS <= age <= MAX_DAYS or value <= 0:
        return None
    mu, sd, logged = _spread(kind, age / 7, int(patient.sex == "male"))
    y = value / 1000 if kind == "weight_g" else value
    return 100 * NormalDist(mu, sd).cdf(math.log(y) if logged else y)


def bands(patient: PatientConfig, kind: str, start: date, end: date) -> list[Band]:
    """One band per day from start to end where the standard applies; [] without a sex."""
    if not patient.sex:
        return []
    out = []
    for i in range((end - start).days + 1):
        day = start + timedelta(days=i)
        age = _age_days(patient, day)
        if MIN_DAYS <= age <= MAX_DAYS:
            out.append((day, *_centiles(kind, age / 7, int(patient.sex == "male"))))
    return out
