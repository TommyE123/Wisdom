"""Monthly invoices for members who pay at the end of the month."""

import sqlite3

from .pricing import price_for


def invoice_total(db: sqlite3.Connection, member_id: int, level: str, month: str) -> int:
    """What a member owes for a month, such as "2027-01"."""
    rows = db.execute(
        "SELECT classes.price FROM bookings JOIN classes ON classes.id = bookings.class_id"
        " WHERE member_id = ? AND status != 'cancelled' AND substr(starts_at, 1, 7) = ?",
        (member_id, month),
    )
    return sum(price_for(level, row["price"]) for row in rows)
