"""Drive time from the Google Routes API. Errors never carry addresses or the key."""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx

URL = "https://routes.googleapis.com/directions/v2:computeRoutes"
FIELD_MASK = "routes.duration,routes.staticDuration"


class ContextFetchError(Exception):
    """A fetch failed. The message is a fixed phrase, never request data."""


@dataclass(frozen=True)
class DriveResult:
    minutes_now: int
    minutes_free: int


def _seconds(value) -> float:
    if not isinstance(value, str) or not value.endswith("s"):
        raise ValueError
    return float(value[:-1])


def _minutes(seconds: float) -> int:
    return max(0, round(seconds / 60))


def fetch(http: httpx.Client, key, origin: str, destination: str, now: datetime) -> DriveResult:
    # httpx logs full request URLs at INFO; keep it quiet whatever the app configures.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # departureTime must not be in the past by the time Google reads it (margin for skew).
    departure = (now.astimezone(UTC) + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    body = {
        "origin": {"address": origin},
        "destination": {"address": destination},
        "travelMode": "DRIVE",
        "routingPreference": "TRAFFIC_AWARE",
        "departureTime": departure,
    }
    headers = {
        "X-Goog-Api-Key": key.reveal() if hasattr(key, "reveal") else key,
        "X-Goog-FieldMask": FIELD_MASK,
    }
    try:
        resp = http.post(URL, json=body, headers=headers)
        resp.raise_for_status()
        route = resp.json()["routes"][0]
        return DriveResult(
            minutes_now=_minutes(_seconds(route["duration"])),
            minutes_free=_minutes(_seconds(route["staticDuration"])),
        )
    except httpx.HTTPStatusError:
        raise ContextFetchError("drive request rejected") from None
    except (httpx.HTTPError, httpx.InvalidURL):
        raise ContextFetchError("drive request failed") from None
    except (ValueError, KeyError, IndexError, TypeError):
        raise ContextFetchError("drive response not understood") from None
