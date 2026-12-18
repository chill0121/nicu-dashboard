"""Run the due context fetches. Never raises; failures keep the last good payload."""

import dataclasses
from datetime import UTC, timedelta

from nicu.context import cache, drive, weather
from nicu.context.weather import StalePoint


def _stamp(now) -> str:
    """When the values were fetched. Kept in the payload so a later failure (which only
    updates fetched_at) still shows when the last good values were read."""
    return now.astimezone(UTC).isoformat(timespec="seconds")


RETRY_S = 60  # a failed fetch is tried again after this long, not after the full cache window


def _retry_at(now, max_age: float):
    """fetched_at to store after a failure: backdated so claim() is due again in RETRY_S."""
    return now - timedelta(seconds=max(0.0, max_age - RETRY_S))


def _do_drive(conn, kind, http, key, origin, dest, now, max_age):
    if key is None:
        cache.put(conn, kind, now, "no_key", None)
        return
    if not cache.claim(conn, kind, now, max_age):
        return
    try:
        r = drive.fetch(http, key, origin, dest, now)
        cache.put(
            conn,
            kind,
            now,
            "ok",
            {"minutes_now": r.minutes_now, "minutes_free": r.minutes_free, "as_of": _stamp(now)},
        )
    except Exception:  # noqa: BLE001 - never raise, never log values
        cache.put(conn, kind, _retry_at(now, max_age), "error", None)


def _do_weather(conn, ctx, http, now, max_age):
    if not cache.claim(conn, "weather", now, max_age):
        return
    try:
        row = cache.get(conn, "nws_point")
        point = row.payload.get("forecastHourly") if row and row.status == "ok" else None
        r = weather.fetch(http, ctx.hospital_lat, ctx.hospital_lon, now, point=point)
        if point is None:
            cache.put(conn, "nws_point", now, "ok", {"forecastHourly": r.point})
        cache.put(
            conn,
            "weather",
            now,
            "ok",
            {
                "now": dataclasses.asdict(r.now),
                "next": [dataclasses.asdict(h) for h in r.next],
                "as_of": _stamp(now),
            },
        )
    except StalePoint:
        cache.delete(conn, "nws_point")  # next run re-resolves /points
        cache.put(conn, "weather", _retry_at(now, max_age), "error", None)
    except Exception:  # noqa: BLE001 - never raise, never log values
        cache.put(conn, "weather", _retry_at(now, max_age), "error", None)


def refresh_context(conn, cfg, http, key, now) -> None:
    """Fetch whatever is due. Never raises; no addresses, coordinates or keys are logged.

    When this is wired into a process, keep the ``httpx`` logger at WARNING or above:
    its INFO lines print full request URLs (which carry coordinates). The fetchers also
    set that level themselves.
    """
    ctx = cfg.context
    if ctx is None:
        return
    try:
        max_age = ctx.cache_minutes * 60
        _do_drive(conn, "drive_out", http, key, ctx.home_address, ctx.hospital_address, now, max_age)
        _do_drive(conn, "drive_back", http, key, ctx.hospital_address, ctx.home_address, now, max_age)
        _do_weather(conn, ctx, http, now, max_age)
    except Exception:  # noqa: BLE001 - never raise, never log values
        return
