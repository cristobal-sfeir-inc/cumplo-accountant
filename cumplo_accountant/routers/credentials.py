"""Connects and disconnects the Cumplo account of a user."""

from datetime import UTC, datetime
from http import HTTPStatus
from logging import getLogger

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, SecretStr

from cumplo_accountant.business import connection
from cumplo_accountant.dependencies import CurrentLedger, CurrentQueue, CurrentSource, CurrentUser, CurrentVault
from cumplo_accountant.ports import LoginRejectedError, SourceError

logger = getLogger(__name__)

router = APIRouter(prefix="/credentials")


class CredentialsPayload(BaseModel):
    """Login of a Cumplo account."""

    email: SecretStr
    password: SecretStr
    rut: SecretStr | None = None  # NOTE: Only needed when the account has several people or companies


@router.put("", status_code=HTTPStatus.ACCEPTED)
def _put_credentials(  # noqa: PLR0913, PLR0917
    payload: CredentialsPayload,
    id_user: CurrentUser,
    source: CurrentSource,
    vault: CurrentVault,
    ledger: CurrentLedger,
    queue: CurrentQueue,
) -> dict:
    """Check a login, save it encrypted and start reading the account."""
    try:
        connection.connect(
            source,
            vault,
            ledger,
            id_user,
            email=payload.email.get_secret_value(),
            password=payload.password.get_secret_value(),
            rut=payload.rut.get_secret_value() if payload.rut else None,
        )
    except LoginRejectedError as error:
        raise HTTPException(HTTPStatus.BAD_REQUEST, detail=error.reason)
    except SourceError as error:
        logger.warning(f"Connection of {id_user} failed with {type(error).__name__}: {error}")
        raise HTTPException(HTTPStatus.BAD_GATEWAY, detail=error.reason)
    except connection.AccountConflictError as error:
        raise HTTPException(HTTPStatus.CONFLICT, detail=str(error))

    logger.info(f"Connected the account of {id_user}")
    queue.add(id_user)
    return {"detail": "Connected. The first reading takes some minutes"}


@router.delete("", status_code=HTTPStatus.NO_CONTENT)
def _delete_credentials(
    id_user: CurrentUser, vault: CurrentVault, ledger: CurrentLedger, *, delete_portfolio: bool = False
) -> None:
    """Remove the login, and everything that was read if asked."""
    if not connection.disconnect(vault, ledger, id_user, datetime.now(UTC), forget=delete_portfolio):
        detail = "The login was removed, but the portfolio is being updated. Try again in ten minutes"
        raise HTTPException(HTTPStatus.CONFLICT, detail=detail)
    logger.info(f"Disconnected the account of {id_user}")
