"""
Keeps the orders in Firestore.

- `investors/{id_user}`: what the system may invest. Every order changes it, which makes them wait for each other.
- `investors/{id_user}/orders/{id}`: by funding request.

They're apart from the portfolios, because those are deleted when somebody disconnects their account.

"""

from datetime import datetime

from google.cloud.firestore import Client, CollectionReference, DocumentReference, Transaction
from google.cloud.firestore import transactional as run_in_transaction

from cumplo_accountant.business.permission import find_objection, use
from cumplo_accountant.models import Order, OrderStatus, Permission


class FirestoreOrderBook:
    """Orders and permissions, kept in Firestore."""

    def __init__(self, client: Client) -> None:
        self._client = client
        self._investors = client.collection("investors")

    def get_permission(self, id_user: str) -> Permission:
        """
        Get what the system may invest for somebody.

        Without settings, nothing.

        """
        return Permission.model_validate(self._investor(id_user).get().to_dict() or {})

    def set_permission(self, id_user: str, permission: Permission) -> None:
        """Replace what the system may invest for somebody."""
        self._investor(id_user).set(permission.model_dump())

    def get(self, id_user: str, id_order: int) -> Order | None:
        """Get an order."""
        data = self._orders(id_user).document(str(id_order)).get().to_dict()
        return Order.model_validate(data) if data else None

    def get_all(self, id_user: str) -> list[Order]:
        """Get every order."""
        return [Order.model_validate(x.to_dict()) for x in self._orders(id_user).stream()]

    def claim(self, id_user: str, order: Order) -> str | None:
        """
        Write the order before sending it, using the permission.

        Only who gets None may send it, once.         Otherwise, return why it can't be sent.

        """
        investor = self._investor(id_user)

        @run_in_transaction
        def write(transaction: Transaction) -> str | None:
            permission = Permission.model_validate(investor.get(transaction=transaction).to_dict() or {})
            orders = [Order.model_validate(x.to_dict()) for x in self._orders(id_user).stream(transaction=transaction)]
            if objection := find_objection(permission, orders, order):
                return objection
            transaction.create(self._orders(id_user).document(str(order.id)), order.model_dump())
            transaction.set(investor, use(permission).model_dump())
            return None

        return write(self._client.transaction())

    def settle(self, id_user: str, id_order: int, status: OrderStatus, at: datetime, reason: str | None = None) -> None:
        """Note what happened to an order, unless it was already known."""
        document = self._orders(id_user).document(str(id_order))

        @run_in_transaction
        def write(transaction: Transaction) -> None:
            order = Order.model_validate(document.get(transaction=transaction).to_dict())
            if order.status.can_become(status):
                transaction.update(document, {"status": status.value, "reason": reason, "updated_at": at})

        write(self._client.transaction())

    def _investor(self, id_user: str) -> DocumentReference:
        return self._investors.document(id_user)

    def _orders(self, id_user: str) -> CollectionReference:
        return self._investor(id_user).collection("orders")
