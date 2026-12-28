"""The studio's database. Times are stored as ISO 8601 text in UTC, and money as whole pence."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE classes (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, starts_at TEXT NOT NULL,
    price INTEGER NOT NULL, capacity INTEGER NOT NULL, level TEXT NOT NULL DEFAULT 'basic'
);
CREATE TABLE bookings (
    id INTEGER PRIMARY KEY, class_id INTEGER NOT NULL, member_id INTEGER NOT NULL,
    status TEXT NOT NULL, position TEXT NOT NULL DEFAULT ''
);
CREATE TABLE payments (
    id INTEGER PRIMARY KEY, member_id INTEGER NOT NULL, amount INTEGER NOT NULL,
    paid_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'paid'
);
CREATE TABLE refunds (
    id INTEGER PRIMARY KEY, payment_id INTEGER NOT NULL, amount INTEGER NOT NULL
);
CREATE TABLE events (id TEXT PRIMARY KEY);
"""


def connect(path: str) -> sqlite3.Connection:
    """Open the database. Transactions are started by `transaction` only."""
    db = sqlite3.connect(path, isolation_level=None)
    db.row_factory = sqlite3.Row
    return db


@contextmanager
def transaction(db: sqlite3.Connection) -> Iterator[None]:
    """Hold the write lock, then commit, or undo everything if there is an error."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")
