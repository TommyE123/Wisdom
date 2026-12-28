"""Dates and times of classes."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

STUDIO = ZoneInfo("Europe/London")
NOTICE_HOURS = 24


def weekly(first: datetime, weeks: int) -> list[datetime]:
    """The start of each class in a weekly course."""
    first = first.astimezone(STUDIO)
    return [first + timedelta(weeks=week) for week in range(weeks)]


def hours_until(start: datetime, now: datetime) -> float:
    """How long until a class starts."""
    return (start - now).total_seconds() / 3600


def is_late_cancellation(start: datetime, now: datetime) -> bool:
    """Whether it is too late to cancel without paying."""
    return hours_until(start, now) < NOTICE_HOURS
