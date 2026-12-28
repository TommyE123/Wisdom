"""Reports for the studio's owner."""

import sqlite3
from collections.abc import Iterator
from datetime import date

PAGE = 100


def monthly_total(db: sqlite3.Connection, year: int, month: int) -> int:
    """Money taken in a month."""
    first = date(year, month, 1)
    following = date(year + month // 12, month % 12 + 1, 1)
    row = db.execute(
        "SELECT COALESCE(SUM(amount), 0) AS total FROM payments WHERE paid_at >= ? AND paid_at < ?",
        (first.isoformat(), following.isoformat()),
    ).fetchone()
    return int(row["total"])


def all_payments(db: sqlite3.Connection, page: int = PAGE) -> Iterator[sqlite3.Row]:
    """Every payment, oldest first, read a page at a time."""
    offset = 0
    while True:
        rows = db.execute(
            "SELECT * FROM payments ORDER BY paid_at, id LIMIT ? OFFSET ?", (page, offset)
        ).fetchall()
        if not rows:
            return
        yield from rows
        offset += page
