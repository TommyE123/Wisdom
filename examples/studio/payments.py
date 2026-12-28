"""Taking and returning payments."""

import sqlite3
import time
import uuid
from typing import Protocol

from .errors import GatewayTimeoutError

ATTEMPTS = 3


class Gateway(Protocol):
    """The payment provider. It ignores a request whose key it has already handled."""

    def charge(self, member_id: int, amount: int, key: str) -> str:
        """Take a payment and return its reference."""

    def refund(self, payment_id: int, amount: int, key: str) -> str:
        """Return a payment and return the reference."""


def charge(gateway: Gateway, member_id: int, amount: int) -> str:
    """Take a payment, trying again if the provider is slow."""
    key = str(uuid.uuid4())
    for attempt in range(1, ATTEMPTS + 1):
        try:
            return gateway.charge(member_id, amount, key)
        except GatewayTimeoutError:
            if attempt == ATTEMPTS:
                raise
            time.sleep(attempt)
    raise AssertionError("unreachable")


def refund(db: sqlite3.Connection, gateway: Gateway, payment_id: int) -> None:
    """Return the whole of a payment."""
    payment = db.execute("SELECT * FROM payments WHERE id = ?", (payment_id,)).fetchone()
    if payment["status"] != "paid":
        raise ValueError("this payment has already been refunded")
    gateway.refund(payment_id, payment["amount"], f"refund-{payment_id}")
    db.execute("UPDATE payments SET status = 'refunded' WHERE id = ?", (payment_id,))
