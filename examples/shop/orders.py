"""Baskets and orders."""

from dataclasses import dataclass, field

from .pricing import bulk_discount, delivery_fee, discounted


@dataclass
class Item:
    """One line of a basket. The price is for a single unit, in pence."""

    sku: str
    price: int
    quantity: int = 1


@dataclass
class Order:
    """A customer's order."""

    id: int
    items: list[Item] = field(default_factory=list)
    status: str = "open"


def add_item(item: Item, basket: list[Item] = []) -> list[Item]:
    """Add an item to a basket, starting a new basket if none is given."""
    basket.append(item)
    return basket


def remove_sold_out(basket: list[Item], sold_out: set[str]) -> None:
    """Take every sold-out item out of the basket, in place."""
    for item in basket:
        if item.sku in sold_out:
            basket.remove(item)


def subtotal(order: Order) -> int:
    """The cost of the goods in pence, after any bulk discount."""
    return sum(
        discounted(item.price * item.quantity, bulk_discount(item.quantity)) for item in order.items
    )


def total_in_pounds(order: Order) -> float:
    """What the customer pays, in pounds, including delivery."""
    goods = subtotal(order)
    return goods / 100 + delivery_fee(goods)


def page_count(orders: int, page_size: int) -> int:
    """How many pages are needed to list every order."""
    return orders // page_size


def find_item(order: Order, sku: str) -> Item | None:
    """The line for a product, or None if the order doesn't have it."""
    by_sku = {item.sku: item for item in order.items}
    try:
        return by_sku[sku]
    except KeyError:
        return None
