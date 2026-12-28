"""Reminders about tomorrow's classes."""

from collections.abc import Callable, Iterable


def send_reminders(members: Iterable[int], send: Callable[[int], None]) -> int:
    """Send a reminder to each member and return how many were sent."""
    sent = 0
    for member in members:
        send(member)
        sent += 1
    return sent
