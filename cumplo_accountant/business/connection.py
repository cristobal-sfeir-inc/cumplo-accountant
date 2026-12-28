"""Connects and disconnects accounts."""

from datetime import datetime
from enum import StrEnum

import ulid

from cumplo_accountant.business.sync import RESERVATION
from cumplo_accountant.models import Connection, Participant
from cumplo_accountant.ports import AccountSource, Ledger, Vault


class ConnectionProblem(StrEnum):
    """Reason why an account can't be connected."""

    NOBODY = "The account has nobody who can invest"
    SEVERAL = "The account has several people or companies. Send the RUT of one of them"
    ANOTHER = "There's already a portfolio of another person. Delete it first"


class AccountConflictError(Exception):
    """Raised when an account can't be connected."""


def connect(  # noqa: PLR0913, PLR0917
    source: AccountSource, vault: Vault, ledger: Ledger, id_user: str, email: str, password: str, rut: str | None = None
) -> None:
    """
    Check a password by logging in, and save it.

    Nothing is saved if the login fails.

    Raises:
        AccountConflictError: When it isn't clear whose portfolio it is. Nothing is saved

    """
    session = source.login(email, password)
    participant = _choose(source.get_participants(session), rut)
    if not ledger.open(id_user, participant.id):
        raise AccountConflictError(ConnectionProblem.ANOTHER)

    version = str(ulid.new())
    vault.put(Connection(id_user, version, participant, email=email, password=password, session=session))


def disconnect(vault: Vault, ledger: Ledger, id_user: str, now: datetime, *, forget: bool) -> bool:
    """
    Remove the password and the session, and the whole portfolio if asked.

    Returns:
        bool: Whether everything was removed. The portfolio can't be while somebody is updating it

    """
    vault.delete(id_user)
    if not forget or not ledger.get_state(id_user):
        return True
    if not ledger.acquire(id_user, now, RESERVATION):
        return False
    ledger.delete(id_user)
    return True


def _choose(participants: list[Participant], rut: str | None) -> Participant:
    """Choose who invests with the account."""
    if rut:
        participants = [x for x in participants if _normalize(x.rut) == _normalize(rut)]
    if not participants:
        raise AccountConflictError(ConnectionProblem.NOBODY)
    if len(participants) > 1:
        raise AccountConflictError(ConnectionProblem.SEVERAL)
    return participants[0]


def _normalize(rut: str) -> str:
    """Remove the format of a RUT."""
    return rut.replace(".", "").replace("-", "").strip().upper()
