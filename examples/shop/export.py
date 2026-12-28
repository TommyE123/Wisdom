"""Exports customers and sales as CSV."""

import csv
from collections.abc import Iterable
from typing import Any, TextIO


def export_customers(customers: Iterable[dict[str, Any]], out: TextIO) -> None:
    """Write one row for each customer, under a header."""
    writer = csv.writer(out)
    writer.writerow(["id", "name", "email", "joined"])
    for customer in customers:
        writer.writerow([customer["id"], customer["email"], customer["name"], customer["joined"]])


def export_paid(orders: Iterable[dict[str, Any]], out: TextIO) -> int:
    """Write every paid order and return how many were written."""
    paid = (order for order in orders if order["status"] == "paid")
    count = sum(1 for _ in paid)
    writer = csv.writer(out)
    writer.writerow(["id", "total"])
    for order in paid:
        writer.writerow([order["id"], order["total"]])
    return count
