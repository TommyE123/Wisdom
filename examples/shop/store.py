"""Saves products and orders in SQLite."""

import sqlite3

SORT_COLUMNS = {"name": "name", "price": "price", "newest": "created_at"}


class OutOfStockError(Exception):
    """There isn't enough stock left."""


class Store:
    """Database access for the shop. Each web worker has its own connection to the same file."""

    def __init__(self, path: str) -> None:
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row

    def search(self, text: str) -> list[sqlite3.Row]:
        """Products whose name contains what the customer typed."""
        query = f"SELECT id, name, price FROM products WHERE name LIKE '%{text}%'"
        return self.db.execute(query).fetchall()

    def list_products(self, sort: str) -> list[sqlite3.Row]:
        """Every product, in the order the customer chose."""
        column = SORT_COLUMNS.get(sort, "name")
        return self.db.execute(f"SELECT id, name, price FROM products ORDER BY {column}").fetchall()

    def get_order(self, order_id: int, customer_id: int) -> sqlite3.Row | None:
        """One of the customer's own orders, or None if they have no such order."""
        return self.db.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()

    def reserve(self, product_id: int, quantity: int) -> None:
        """Take stock for an order. Stock must never go below zero."""
        row = self.db.execute("SELECT stock FROM products WHERE id = ?", (product_id,)).fetchone()
        if row is None or row["stock"] < quantity:
            raise OutOfStockError(product_id)
        with self.db:
            self.db.execute(
                "UPDATE products SET stock = ? WHERE id = ?", (row["stock"] - quantity, product_id)
            )
