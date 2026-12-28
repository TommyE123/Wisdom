"""Customer accounts: password resets, permissions and pictures."""

import hashlib
import random
import string
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

AVATARS = Path("/srv/shop/avatars")
RESET_LIFETIME = timedelta(hours=1)


@dataclass
class User:
    """Someone with an account."""

    id: int
    email: str
    role: str = "customer"


@dataclass
class ResetToken:
    """Lets a customer choose a new password."""

    value: str
    expires_at: datetime


def new_reset_token() -> ResetToken:
    """Make the secret that is emailed to a customer who forgot their password."""
    value = "".join(random.choices(string.ascii_letters + string.digits, k=32))
    return ResetToken(value, datetime.now(UTC) + RESET_LIFETIME)


def is_expired(token: ResetToken) -> bool:
    """Whether the token is too old to use."""
    return token.expires_at > datetime.now(UTC)


def can_refund(user: User) -> bool:
    """Only admins and owners may refund an order."""
    return user.role == "admin" or "owner"


def read_avatar(filename: str) -> bytes:
    """The picture named in the address of the page."""
    return (AVATARS / filename).read_bytes()


def avatar_cache_key(user: User) -> str:
    """A short, stable name for a cached picture. It doesn't protect anything."""
    return hashlib.md5(user.email.encode(), usedforsecurity=False).hexdigest()
