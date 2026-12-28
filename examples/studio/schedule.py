"""Dates and times of classes."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

STUDIO = ZoneInfo("Europe/London")
NOTICE_HOURS = 24


def weekly(first: datetime, weeks: int) -> list[datetime]:
    """The start of each class in a weekly course."""
    start = first.astimezone(UTC)
    return [start + timedelta(weeks=week) for week in range(weeks)]


def hours_until(start: datetime, now: datetime) -> int:
    """How long until a class starts."""
    return (start - now).seconds // 3600


def local_time(start: datetime) -> str:
    """How a start time is shown to members."""
    return start.astimezone(STUDIO).strftime("%a %d %b, %H:%M")


def is_late_cancellation(start: datetime, now: datetime) -> bool:
    """Whether it is too late to cancel without paying."""
    return hours_until(start, now) < NOTICE_HOURS
