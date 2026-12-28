"""Booking and cancelling places in a class, and the waiting list."""

import sqlite3

from .db import transaction


def spaces_left(db: sqlite3.Connection, class_id: int) -> int:
    """How many more people can book."""
    row = db.execute(
        "SELECT capacity - (SELECT COUNT(*) FROM bookings"
        " WHERE class_id = classes.id AND status = 'confirmed') AS spaces"
        " FROM classes WHERE id = ?",
        (class_id,),
    ).fetchone()
    return int(row["spaces"])


def book(db: sqlite3.Connection, class_id: int, member_id: int) -> int:
    """Book a place, or join the waiting list, and return the booking's number."""
    with transaction(db):
        if spaces_left(db, class_id) > 0:
            added = db.execute(
                "INSERT INTO bookings (class_id, member_id, status) VALUES (?, ?, 'confirmed')",
                (class_id, member_id),
            )
        else:
            queued = db.execute(
                "SELECT COUNT(*) FROM bookings WHERE class_id = ? AND position != ''", (class_id,)
            ).fetchone()[0]
            added = db.execute(
                "INSERT INTO bookings (class_id, member_id, status, position)"
                " VALUES (?, ?, 'waiting', ?)",
                (class_id, member_id, queued + 1),
            )
    return int(added.lastrowid or 0)


def cancel(db: sqlite3.Connection, booking_id: int) -> int | None:
    """Give up a place. Returns the member who gets it from the waiting list, if there is one."""
    with transaction(db):
        booking = db.execute("SELECT * FROM bookings WHERE id = ?", (booking_id,)).fetchone()
        db.execute("UPDATE bookings SET status = 'cancelled' WHERE id = ?", (booking_id,))
        if booking["status"] != "confirmed":
            return None
        following = db.execute(
            "SELECT * FROM bookings WHERE class_id = ? AND status = 'waiting'"
            " ORDER BY position LIMIT 1",
            (booking["class_id"],),
        ).fetchone()
        if following is None:
            return None
        db.execute("UPDATE bookings SET status = 'confirmed' WHERE id = ?", (following["id"],))
        return int(following["member_id"])
