"""
Keeps each portfolio in Firestore.

- `portfolios/{id_user}`: how up to date it is, and its totals.
- `credits`, `movements` and `losses`: its subcollections, by ID. Losses are apart so that no reading replaces them.

"""

from datetime import datetime, timedelta
from typing import Any

import ulid
from cumplo_common.models.base_model import BaseModel
from google.api_core.exceptions import NotFound
from google.cloud.firestore import Client, CollectionReference, DocumentReference, Transaction
from google.cloud.firestore import transactional as run_in_transaction

from cumplo_accountant.models import Credit, Loss, Movement, PortfolioState

BATCH_SIZE = 200


class FirestoreLedger:
    """Portfolios, kept in Firestore."""

    def __init__(self, client: Client) -> None:
        self._client = client
        self._portfolios = client.collection("portfolios")

    def open(self, id_user: str, id_participant: int) -> bool:
        """
        Create a portfolio if there's none.

        Return False if there's one that belongs to somebody else.

        """
        document = self._portfolios.document(id_user)

        @run_in_transaction
        def create(transaction: Transaction) -> bool:
            if data := document.get(transaction=transaction).to_dict():
                return data["id_participant"] == id_participant
            transaction.set(document, PortfolioState(id_participant=id_participant).model_dump())
            return True

        return create(self._client.transaction())

    def get_state(self, id_user: str) -> PortfolioState | None:
        """Get how up to date the portfolio is."""
        data = self._portfolios.document(id_user).get().to_dict()
        return PortfolioState.model_validate(data) if data else None

    def update_state(self, id_user: str, **changes: Any) -> None:
        """Change some fields of an existing state."""
        values = {k: v.model_dump() if isinstance(v, BaseModel) else v for k, v in changes.items()}
        try:
            self._portfolios.document(id_user).update(values)
        except NotFound:
            return

    def request(self, id_user: str, at: datetime, interval: timedelta) -> bool:
        """Note that a reading was requested, unless another one was within the interval."""
        document = self._portfolios.document(id_user)

        @run_in_transaction
        def note(transaction: Transaction) -> bool:
            data = document.get(transaction=transaction).to_dict()
            if not data or (data.get("requested_at") and at - data["requested_at"] < interval):
                return False
            transaction.update(document, {"requested_at": at})
            return True

        return note(self._client.transaction())

    def acquire(self, id_user: str, at: datetime, duration: timedelta) -> str | None:
        """
        Reserve the portfolio for one worker, and return the reservation.

        None if it's taken or doesn't exist.

        """
        document = self._portfolios.document(id_user)
        reservation = str(ulid.new())

        @run_in_transaction
        def reserve(transaction: Transaction) -> str | None:
            data = document.get(transaction=transaction).to_dict()
            if not data or (data.get("reservation") and data["reserved_until"] > at):
                return None
            transaction.update(document, {"reservation": reservation, "reserved_until": at + duration})
            return reservation

        return reserve(self._client.transaction())

    def release(self, id_user: str, reservation: str) -> None:
        """End a reservation, if it's still ours."""
        document = self._portfolios.document(id_user)

        @run_in_transaction
        def end(transaction: Transaction) -> None:
            data = document.get(transaction=transaction).to_dict()
            if data and data.get("reservation") == reservation:
                transaction.update(document, {"reservation": None})

        end(self._client.transaction())

    def get_credits(self, id_user: str) -> list[Credit]:
        """Get every credit."""
        return [Credit.model_validate(x.to_dict()) for x in self._credits(id_user).stream()]

    def get_credit(self, id_user: str, id_credit: int) -> Credit | None:
        """Get a credit."""
        data = self._credits(id_user).document(str(id_credit)).get().to_dict()
        return Credit.model_validate(data) if data else None

    def save_credits(self, id_user: str, credits_: list[Credit]) -> None:
        """Create or replace credits."""
        self._save(self._credits(id_user), {x.id: x for x in credits_})

    def get_movements(self, id_user: str) -> list[Movement]:
        """Get every movement."""
        return [Movement.model_validate(x.to_dict()) for x in self._movements(id_user).stream()]

    def save_movements(self, id_user: str, movements: list[Movement]) -> None:
        """Create or replace movements."""
        self._save(self._movements(id_user), {x.id: x for x in movements})

    def get_losses(self, id_user: str) -> dict[int, Loss]:
        """Get the credits marked as lost, by ID."""
        return {int(x.id): Loss.model_validate(x.to_dict()) for x in self._losses(id_user).stream()}

    def save_loss(self, id_user: str, loss: Loss) -> None:
        """Mark a credit as lost."""
        self._losses(id_user).document(str(loss.id_credit)).set(loss.json())

    def delete_loss(self, id_user: str, id_credit: int) -> None:
        """Unmark a credit as lost."""
        self._losses(id_user).document(str(id_credit)).delete()

    def delete(self, id_user: str) -> None:
        """Remove the whole portfolio."""
        self._client.recursive_delete(self._portfolios.document(id_user))

    def _save(self, collection: CollectionReference, models: dict[int, Any]) -> None:
        """Write many documents, in batches."""
        items = list(models.items())
        for start in range(0, len(items), BATCH_SIZE):
            batch = self._client.batch()
            for id_, model in items[start : start + BATCH_SIZE]:
                batch.set(collection.document(str(id_)), model.json())
            batch.commit()

    def _portfolio(self, id_user: str) -> DocumentReference:
        return self._portfolios.document(id_user)

    def _credits(self, id_user: str) -> CollectionReference:
        return self._portfolio(id_user).collection("credits")

    def _movements(self, id_user: str) -> CollectionReference:
        return self._portfolio(id_user).collection("movements")

    def _losses(self, id_user: str) -> CollectionReference:
        return self._portfolio(id_user).collection("losses")
