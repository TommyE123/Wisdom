"""Messages from the payment provider."""

import hashlib
import hmac
import json
import sqlite3
from collections.abc import Callable
from typing import Any

from .errors import SignatureError


def verify(secret: bytes, body: bytes, signature: str) -> None:
    """Refuse a message that the payment provider didn't sign."""
    expected = hmac.new(secret, body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected.encode(), signature.encode()):
        raise SignatureError


def receive(db: sqlite3.Connection, body: bytes, handle: Callable[[dict[str, Any]], None]) -> bool:
    """Handle a message once. Returns whether it was new."""
    event = json.loads(body)
    if db.execute("SELECT 1 FROM events WHERE id = ?", (event["id"],)).fetchone():
        return False
    handle(event)
    db.execute("INSERT INTO events (id) VALUES (?)", (event["id"],))
    return True
