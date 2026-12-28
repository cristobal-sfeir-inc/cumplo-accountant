"""Port that keeps each person's portfolio."""

from datetime import datetime, timedelta
from typing import Any, Protocol

from cumplo_accountant.models import Credit, Loss, Movement, PortfolioState


class Ledger(Protocol):
    """Keeps what was read from each account."""

    def open(self, id_user: str, id_participant: int) -> bool:
        """
        Create a portfolio if there's none.

        Return False if there's one that belongs to somebody else.

        """
        ...

    def get_state(self, id_user: str) -> PortfolioState | None:
        """Get how up to date the portfolio is."""
        ...

    def update_state(self, id_user: str, **changes: Any) -> None:
        """Change some fields of an existing state."""
        ...

    def request(self, id_user: str, at: datetime, interval: timedelta) -> bool:
        """Note that a reading was requested, unless another one was within the interval."""
        ...

    def acquire(self, id_user: str, at: datetime, duration: timedelta) -> str | None:
        """
        Reserve the portfolio for one worker, and return the reservation.

        None if it's taken or doesn't exist.

        """
        ...

    def release(self, id_user: str, reservation: str) -> None:
        """End a reservation, if it's still ours."""
        ...

    def get_credits(self, id_user: str) -> list[Credit]:
        """Get every credit."""
        ...

    def get_credit(self, id_user: str, id_credit: int) -> Credit | None:
        """Get a credit."""
        ...

    def save_credits(self, id_user: str, credits_: list[Credit]) -> None:
        """Create or replace credits."""
        ...

    def get_movements(self, id_user: str) -> list[Movement]:
        """Get every movement."""
        ...

    def save_movements(self, id_user: str, movements: list[Movement]) -> None:
        """Create or replace movements."""
        ...

    def get_losses(self, id_user: str) -> dict[int, Loss]:
        """Get the credits marked as lost, by ID."""
        ...

    def save_loss(self, id_user: str, loss: Loss) -> None:
        """Mark a credit as lost."""
        ...

    def delete_loss(self, id_user: str, id_credit: int) -> None:
        """Unmark a credit as lost."""
        ...

    def delete(self, id_user: str) -> None:
        """Remove the whole portfolio."""
        ...
