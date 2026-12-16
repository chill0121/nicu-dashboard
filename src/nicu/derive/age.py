"""Day of life, corrected age and NICU stay length."""

from dataclasses import dataclass
from datetime import date

from nicu.config import DEFAULT_TIMEZONE, PatientConfig
from nicu.derive.timeutil import local_day


@dataclass(frozen=True)
class AgeInfo:
    day_of_life: int
    corrected_weeks: int
    corrected_days: int
    stay_days: int | None


def age_info(
    patient: PatientConfig,
    stay: dict | None,
    today: date,
    stay_override: date | None = None,
    tz: str = DEFAULT_TIMEZONE,
) -> AgeInfo:
    """Birth day is day 0. Corrected age = GA at birth + day of life.

    Stay days count from the override date if given, else from admitted_at (local day),
    up to discharged_at (local day) if discharged, else today. None if no start is known.
    """
    dol = (today - patient.birth_date).days
    weeks, days = divmod(patient.ga_weeks * 7 + patient.ga_days + dol, 7)
    start = stay_override
    if start is None and stay and stay.get("admitted_at"):
        start = local_day(stay["admitted_at"], tz)
    stay_days = None
    if start is not None:
        end = today
        if stay and stay.get("discharged_at"):
            end = local_day(stay["discharged_at"], tz)
        stay_days = (end - start).days
    return AgeInfo(dol, weeks, days, stay_days)
