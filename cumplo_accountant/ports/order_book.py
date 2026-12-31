"""Port that keeps what was invested by the system, and what it's allowed to do."""

from datetime import datetime
from typing import Protocol

from cumplo_accountant.models import Order, OrderStatus, Permission


class OrderBook(Protocol):
    """
    Keeps the orders of each person.

    They're never deleted, not even with the portfolio.

    """

    def get_permission(self, id_user: str) -> Permission:
        """
        Get what the system may invest for somebody.

        Without settings, nothing.

        """
        ...

    def set_permission(self, id_user: str, permission: Permission) -> None:
        """Replace what the system may invest for somebody."""
        ...

    def get(self, id_user: str, id_order: int) -> Order | None:
        """Get an order."""
        ...

    def get_all(self, id_user: str) -> list[Order]:
        """Get every order."""
        ...

    def claim(self, id_user: str, order: Order) -> str | None:
        """
        Write the order before sending it, using the permission.

        Only who gets None may send it, once.         Otherwise, return why it can't be sent.

        """
        ...

    def settle(self, id_user: str, id_order: int, status: OrderStatus, at: datetime, reason: str | None = None) -> None:
        """Note what happened to an order, unless it was already known."""
        ...
