"""The web address that the payment provider calls."""

import logging
import sqlite3
from collections.abc import Callable
from typing import Any

from .errors import SignatureError
from .webhooks import receive, verify

log = logging.getLogger(__name__)


def payment_webhook(
    db: sqlite3.Connection,
    secret: bytes,
    body: bytes,
    signature: str,
    handle: Callable[[dict[str, Any]], None],
) -> int:
    """The HTTP status to answer with. The provider sends the message again after a 500."""
    try:
        verify(secret, body, signature)
        receive(db, body, handle)
    except SignatureError:
        return 401
    except Exception:
        log.exception("a payment message couldn't be handled")
        return 500
    return 200
