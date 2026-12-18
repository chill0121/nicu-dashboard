"""Hourly forecast from api.weather.gov. Errors never carry coordinates."""

import logging
from dataclasses import dataclass
from datetime import datetime

import httpx

from nicu.context.drive import ContextFetchError

BASE = "https://api.weather.gov"
HEADERS = {"User-Agent": "nicu-dashboard", "Accept": "application/geo+json"}
NEXT_HOURS = 6


@dataclass(frozen=True)
class Hour:
    start_local: str
    temp_f: int
    short: str
    precip_pct: int | None


@dataclass(frozen=True)
class WeatherResult:
    now: Hour
    next: list[Hour]
    point: str  # the forecastHourly URL, cacheable indefinitely


def _hour(p: dict) -> Hour:
    temp = p["temperature"]
    if str(p.get("temperatureUnit", "F")).upper() == "C":
        temp = temp * 9 / 5 + 32
    pop = (p.get("probabilityOfPrecipitation") or {}).get("value")
    return Hour(
        start_local=str(p["startTime"]),
        temp_f=round(temp),
        short=str(p["shortForecast"]),
        precip_pct=None if pop is None else round(pop),
    )


class StalePoint(ContextFetchError):
    """The cached forecast URL no longer works; the caller should re-resolve /points."""


def _valid_forecast_url(url) -> bool:
    if not isinstance(url, str):
        return False
    try:
        parsed = httpx.URL(url)
    except httpx.InvalidURL:
        return False
    return parsed.scheme == "https" and parsed.host == "api.weather.gov"


def fetch(
    http: httpx.Client, lat: float, lon: float, now: datetime, point: str | None = None
) -> WeatherResult:
    logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO lines carry URLs
    cached = point is not None
    if cached and not _valid_forecast_url(point):
        raise StalePoint("cached forecast url invalid")
    try:
        if point is None:
            r = http.get(f"{BASE}/points/{lat:.4f},{lon:.4f}", headers=HEADERS)
            r.raise_for_status()
            point = r.json()["properties"]["forecastHourly"]
            if not _valid_forecast_url(point):
                raise ValueError
        r = http.get(point, headers=HEADERS)
        r.raise_for_status()
        try:
            doc = r.json()
        except ValueError:
            if cached:
                raise StalePoint("forecast response not json") from None
            raise
        periods = doc["properties"]["periods"]
        current = 0
        for i, p in enumerate(periods):
            if datetime.fromisoformat(p["startTime"]) <= now:
                current = i
        hours = [_hour(p) for p in periods[current : current + 1 + NEXT_HOURS]]
        return WeatherResult(now=hours[0], next=hours[1:], point=point)
    except StalePoint:
        raise
    except httpx.HTTPStatusError as exc:
        if cached and exc.response.status_code in (403, 404):
            raise StalePoint("forecast url rejected") from None
        raise ContextFetchError("weather request rejected") from None
    except (httpx.HTTPError, httpx.InvalidURL):
        raise ContextFetchError("weather request failed") from None
    except (ValueError, KeyError, IndexError, TypeError):
        raise ContextFetchError("weather response not understood") from None
