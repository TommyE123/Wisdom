"""Messages from the payment provider."""

import hashlib
import hmac
import json
import logging
import sqlite3
from collections.abc import Callable
from typing import Any

from .errors import SignatureError

log = logging.getLogger(__name__)


def verify(secret: bytes, body: bytes, signature: str) -> None:
    """Refuse a message that the payment provider didn't sign."""
    expected = hmac.new(secret, body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected.encode(), signature.encode()):
        raise SignatureError


def receive(db: sqlite3.Connection, body: bytes, handle: Callable[[dict[str, Any]], None]) -> bool:
    """Handle a message once. Returns whether it was new."""
    event = json.loads(body)
    added = db.execute("INSERT OR IGNORE INTO events (id) VALUES (?)", (event["id"],))
    if added.rowcount == 0:
        return False
    try:
        handle(event)
    except Exception:
        log.warning("message %s of type %s failed", event["id"], event.get("type"))
        raise
    return True
