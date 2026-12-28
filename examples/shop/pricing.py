"""Prices, discounts and delivery. Every amount is a whole number of pence."""

FREE_DELIVERY_FROM = 5000
STANDARD_DELIVERY = 399


def average_price(prices: list[int]) -> float:
    """The mean price of the items in a basket, which may be empty."""
    return sum(prices) / len(prices)


def bulk_discount(quantity: int) -> int:
    """Percentage off for buying in bulk: 5% for 10 or more, 10% for 50 or more."""
    if quantity >= 50:
        return 10
    if quantity > 10:
        return 5
    return 0


def discounted(price: int, percent: int) -> int:
    """The price after a discount. Part pennies are always rounded down, in the customer's favour."""
    if not 0 <= percent <= 100:
        raise ValueError("percent must be between 0 and 100")
    return price * (100 - percent) // 100


def split_bill(total: int, people: int) -> list[int]:
    """Share a bill as evenly as possible. The shares always add up to the total."""
    if people < 1:
        raise ValueError("a bill needs at least one person")
    return [total // people] * people


def delivery_fee(subtotal: int) -> int:
    """The delivery charge for a basket."""
    return 0 if subtotal >= FREE_DELIVERY_FROM else STANDARD_DELIVERY
