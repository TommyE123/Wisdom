"""Taking and returning payments."""

import sqlite3
import time
import uuid
from collections.abc import Callable
from typing import Protocol

from .db import transaction
from .errors import PaymentError

ATTEMPTS = 3


class Gateway(Protocol):
    """The payment provider. It ignores a request whose key it has already handled."""

    def charge(self, member_id: int, amount: int, key: str) -> str:
        """Take a payment and return its reference."""

    def refund(self, payment_id: int, amount: int, key: str) -> str:
        """Return a payment and return the reference."""


def _retry(call: Callable[[], str]) -> str:
    """Call the payment provider, trying again if it fails."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            return call()
        except PaymentError:
            if attempt == ATTEMPTS:
                raise
            time.sleep(attempt)
    raise AssertionError("unreachable")


def charge(gateway: Gateway, member_id: int, amount: int) -> str:
    """Take a payment, trying again if the provider is slow."""
    return _retry(lambda: gateway.charge(member_id, amount, str(uuid.uuid4())))


def refund(
    db: sqlite3.Connection, gateway: Gateway, payment_id: int, amount: int | None = None
) -> None:
    """Return a payment, or part of it."""
    with transaction(db):
        payment = db.execute("SELECT * FROM payments WHERE id = ?", (payment_id,)).fetchone()
        if payment["status"] != "paid":
            raise ValueError("this payment has already been refunded")
        returned = payment["amount"] if amount is None else amount
        if not 0 < returned <= payment["amount"]:
            raise ValueError("a refund can't be more than the payment")
        added = db.execute(
            "INSERT INTO refunds (payment_id, amount) VALUES (?, ?)", (payment_id, returned)
        )
        key = f"refund-{payment_id}-{added.lastrowid}"
        _retry(lambda: gateway.refund(payment_id, returned, key))
        if returned == payment["amount"]:
            db.execute("UPDATE payments SET status = 'refunded' WHERE id = ?", (payment_id,))
