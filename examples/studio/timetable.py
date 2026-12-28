"""The public timetable."""

import sqlite3
from typing import Any

from .cache import cached


def _load(db: sqlite3.Connection, day: str) -> list[dict[str, Any]]:
    rows = db.execute(
        "SELECT * FROM classes WHERE substr(starts_at, 1, 10) = ? ORDER BY starts_at", (day,)
    )
    return [dict(row) for row in rows]


def timetable(db: sqlite3.Connection, day: str) -> list[dict[str, Any]]:
    """The classes on a day, earliest first."""
    return cached(f"timetable:{day}", lambda: _load(db, day))
