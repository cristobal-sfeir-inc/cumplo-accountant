"""
Decides whether somebody's permission covers an order.

Pure functions, used inside the transaction that writes the order.

"""

from collections.abc import Iterable

from cumplo_accountant.models import Order, Permission


def find_refusal(permission: Permission, amount: int) -> str | None:
    """Get why somebody doesn't allow an amount, which only they can change."""
    maximum = permission.maximum_per_order
    refusals = {
        "Investing isn't allowed": not permission.enabled,
        "There's no maximum per order": maximum is None,
        "There are no orders left": permission.orders_left == 0,
        "It's over the maximum per order": maximum is not None and amount > maximum,
    }
    return next((reason for reason, applies in refusals.items() if applies), None)


def find_objection(permission: Permission, orders: Iterable[Order], order: Order | None = None) -> str | None:
    """Get why nothing can be sent, or why an order can't."""
    if refusal := find_refusal(permission, order.amount if order else 0):
        return refusal
    known = list(orders)
    if order and any(x.id == order.id for x in known):
        return "It was already sent"
    return "Another order is unresolved" if any(x.status.is_unresolved for x in known) else None


def use(permission: Permission) -> Permission:
    """Get what's left of a permission after an order."""
    if permission.orders_left is None:
        return permission
    return permission.model_copy(update={"orders_left": permission.orders_left - 1})
