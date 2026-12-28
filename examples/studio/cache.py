"""A small cache for pages that many people ask for."""

import time
from collections.abc import Callable
from typing import Any

LIFETIME = 60.0

_entries: dict[str, tuple[float, Any]] = {}


def cached[T](key: str, load: Callable[[], T]) -> T:
    """The stored value for a key, loading it if it is missing or too old."""
    found = _entries.get(key)
    if found and time.monotonic() - found[0] < LIFETIME:
        return found[1]  # type: ignore[no-any-return]
    value = load()
    _entries[key] = (time.monotonic(), value)
    return value


def clear() -> None:
    """Forget everything."""
    _entries.clear()
