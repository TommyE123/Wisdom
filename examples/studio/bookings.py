"""Booking and cancelling places in a class."""

import sqlite3

from .db import transaction
from .errors import ClassFullError


def spaces_left(db: sqlite3.Connection, class_id: int) -> int:
    """How many more people can book."""
    row = db.execute(
        "SELECT capacity - (SELECT COUNT(*) FROM bookings"
        " WHERE class_id = classes.id AND status != 'cancelled') AS spaces"
        " FROM classes WHERE id = ?",
        (class_id,),
    ).fetchone()
    return int(row["spaces"])


def book(db: sqlite3.Connection, class_id: int, member_id: int) -> int:
    """Book a place and return the booking's number."""
    with transaction(db):
        if spaces_left(db, class_id) < 1:
            raise ClassFullError(class_id)
        added = db.execute(
            "INSERT INTO bookings (class_id, member_id, status) VALUES (?, ?, 'confirmed')",
            (class_id, member_id),
        )
    return int(added.lastrowid or 0)


def cancel(db: sqlite3.Connection, booking_id: int) -> None:
    """Give up a place."""
    with transaction(db):
        db.execute("UPDATE bookings SET status = 'cancelled' WHERE id = ?", (booking_id,))
