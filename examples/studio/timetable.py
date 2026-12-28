"""The public timetable."""

import sqlite3
from typing import Any

from .cache import cached


def _load(db: sqlite3.Connection, day: str, levels: list[str]) -> list[dict[str, Any]]:
    marks = ", ".join("?" * len(levels))
    rows = db.execute(
        "SELECT *, (SELECT COUNT(*) FROM bookings WHERE class_id = classes.id"
        " AND status = 'confirmed') AS booked FROM classes"
        f" WHERE substr(starts_at, 1, 10) = ? AND level IN ({marks}) ORDER BY starts_at",
        (day, *levels),
    )
    return [dict(row) for row in rows]


def timetable(db: sqlite3.Connection, day: str, *, advanced: bool = False) -> list[dict[str, Any]]:
    """The classes on a day that a member may join, earliest first."""
    levels = ["basic", "advanced"] if advanced else ["basic"]
    return cached(f"timetable:{day}", lambda: _load(db, day, levels))


def most_popular(
    db: sqlite3.Connection, day: str, *, advanced: bool = False, limit: int = 3
) -> list[dict[str, Any]]:
    """The busiest classes on a day, for the home page."""
    classes = timetable(db, day, advanced=advanced)
    classes.sort(key=lambda c: c["booked"], reverse=True)
    return classes[:limit]
