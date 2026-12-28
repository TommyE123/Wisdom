"""Prices and member discounts."""

from decimal import ROUND_HALF_UP, Decimal

DISCOUNTS = {"silver": Decimal("0.10"), "gold": Decimal("0.20"), "student": Decimal("0.125")}


def member_discount(level: str) -> Decimal:
    """The discount for a membership level."""
    return DISCOUNTS.get(level, Decimal(0))


def price_for(level: str, price: int) -> int:
    """The price of a class for a member."""
    due = price * (1 - member_discount(level))
    return int(due.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def instalments(total: int, count: int) -> list[int]:
    """Split the price of a course into payments. Any odd pennies go on the first ones."""
    each, extra = divmod(total, count)
    return [each + 1] * extra + [each] * (count - extra)
