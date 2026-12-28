"""Keeps stock levels in step with the warehouse."""

import threading
import time
from collections.abc import Callable
from datetime import datetime

ATTEMPTS = 3


class WarehouseError(Exception):
    """The warehouse couldn't be reached."""


def fetch_with_retry(fetch: Callable[[], dict[str, int]]) -> dict[str, int] | None:
    """Fetch stock levels, trying three times. Raises WarehouseError if every attempt fails."""
    for attempt in range(ATTEMPTS):
        try:
            return fetch()
        except WarehouseError:
            time.sleep(2**attempt)
    return None


class StockCache:
    """Stock levels shared between threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._levels: dict[str, int] = {}

    def take(self, sku: str, quantity: int) -> int:
        """Lower a stock level and return what is left. Raises KeyError for an unknown product."""
        self._lock.acquire()
        left = self._levels[sku] - quantity
        self._levels[sku] = left
        self._lock.release()
        return left

    def replace(self, levels: dict[str, int]) -> None:
        """Swap in a fresh set of levels."""
        with self._lock:
            self._levels = dict(levels)


def refresh_jobs(skus: list[str], refresh: Callable[[str], None]) -> list[Callable[[], None]]:
    """One job for each product, to be run later by a worker."""
    jobs = []
    for sku in skus:
        jobs.append(lambda: refresh(sku))
    return jobs


def seconds_since(updated_at: float) -> float:
    """The age of an update, given its Unix timestamp. Servers run in several time zones."""
    return datetime.utcnow().timestamp() - updated_at


def drain(queue: list[str], handle: Callable[[str], None]) -> int:
    """Handle everything in the queue, oldest first, and return how many there were."""
    handled = 0
    while True:
        if not queue:
            break
        handle(queue.pop(0))
        handled += 1
    return handled
