"""Reports for the studio's owner."""

import sqlite3
from calendar import monthrange
from collections.abc import Iterator
from datetime import date

PAGE = 100


def monthly_total(db: sqlite3.Connection, year: int, month: int) -> int:
    """Money taken in a month."""
    first = date(year, month, 1)
    last = date(year, month, monthrange(year, month)[1])
    row = db.execute(
        "SELECT COALESCE(SUM(amount), 0) AS total FROM payments WHERE paid_at BETWEEN ? AND ?",
        (first.isoformat(), last.isoformat()),
    ).fetchone()
    return int(row["total"])


def all_payments(db: sqlite3.Connection, page: int = PAGE) -> Iterator[sqlite3.Row]:
    """Every payment, oldest first, read a page at a time."""
    after = ""
    while True:
        rows = db.execute(
            "SELECT * FROM payments WHERE paid_at > ? ORDER BY paid_at, id LIMIT ?", (after, page)
        ).fetchall()
        if not rows:
            return
        yield from rows
        after = rows[-1]["paid_at"]


def page_count(db: sqlite3.Connection, page: int = PAGE) -> int:
    """How many pages the list of payments fills."""
    total = db.execute("SELECT COUNT(*) FROM payments").fetchone()[0]
    return -(-total // page)
