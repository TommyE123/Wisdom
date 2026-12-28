"""Reminders about tomorrow's classes."""

from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor

WORKERS = 8


def send_reminders(members: Iterable[int], send: Callable[[int], None]) -> int:
    """Send a reminder to each member and return how many were sent."""
    waiting = list(members)
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        pool.map(send, waiting)
    return len(waiting)


def reminder_jobs(members: Iterable[int], send: Callable[[int], None]) -> list[Callable[[], None]]:
    """One job for each member, for the overnight queue."""
    return [lambda member=member: send(member) for member in members]
