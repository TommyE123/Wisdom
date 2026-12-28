"""Prices and member discounts."""

DISCOUNTS = {"silver": 10, "gold": 20}


def member_discount(level: str) -> int:
    """The discount for a membership level."""
    return DISCOUNTS.get(level, 0)


def price_for(level: str, price: int) -> int:
    """The price of a class for a member."""
    return price * (100 - member_discount(level)) // 100
