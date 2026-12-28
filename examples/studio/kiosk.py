"""Walk-in sales at the front desk."""

from .pricing import member_discount

MAT_HIRE = 150


def walk_in_price(level: str, price: int, *, mat: bool = False) -> int:
    """What the front desk charges, in pence."""
    due = price * (100 - member_discount(level)) // 100
    return due + MAT_HIRE if mat else due
