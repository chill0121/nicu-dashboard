"""Local-day helpers. Stored timestamps are UTC; display days are in the configured zone."""

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo


def local_day(ts_iso: str, tz: str) -> date:
    dt = datetime.fromisoformat(ts_iso)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(ZoneInfo(tz)).date()


def today(now: datetime, tz: str) -> date:
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    return now.astimezone(ZoneInfo(tz)).date()
