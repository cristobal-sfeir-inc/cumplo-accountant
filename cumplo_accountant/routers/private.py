"""Private routes: endpoints that only the system calls, through Pub/Sub."""

from http import HTTPStatus
from logging import getLogger

from cumplo_common.dependencies import is_admin
from cumplo_common.models import InvestmentRequest
from fastapi import APIRouter, Depends, HTTPException
from fastapi.requests import Request

from cumplo_accountant.business.orders import BusyError
from cumplo_accountant.business.sync import Outcome
from cumplo_accountant.dependencies import (
    CurrentAlerts,
    CurrentOrders,
    CurrentQueue,
    CurrentSynchronizer,
    CurrentUser,
    CurrentVault,
)

logger = getLogger(__name__)

router = APIRouter()


@router.post("/sync/all", status_code=HTTPStatus.NO_CONTENT, dependencies=[Depends(is_admin)])
def _request_all(vault: CurrentVault, queue: CurrentQueue) -> None:
    """Request the reading of every connected account, each one apart."""
    for id_user in (users := vault.list_valid()):
        queue.add(id_user)
    logger.info(f"Requested the reading of {len(users)} accounts")


@router.post("/sync", status_code=HTTPStatus.NO_CONTENT)
def _sync(
    id_user: CurrentUser,
    synchronizer: CurrentSynchronizer,
    queue: CurrentQueue,
    alerts: CurrentAlerts,
    orders: CurrentOrders,
) -> None:
    """
    Read the account of the user in the event.

    It succeeds even if Cumplo fails, because the next hour tries again and repeating it sooner would add logins.

    """
    outcome = synchronizer.run(id_user)
    logger.info(f"Reading of {id_user} ended: {outcome}")
    if outcome is Outcome.PARTIAL:
        queue.add(id_user)
    if outcome is Outcome.COMPLETE:
        for step in (orders.reconcile, alerts.run):
            try:
                step(id_user)
            except Exception:
                logger.exception(f"Something failed after reading {id_user}. The next reading tries again")


@router.post("/orders", status_code=HTTPStatus.NO_CONTENT)
def _execute_order(request: Request, id_user: CurrentUser, payload: InvestmentRequest, orders: CurrentOrders) -> None:
    """
    Invest for the user in the event.

    It only fails if nothing was sent and it should be tried again.

    """
    if not getattr(request.state, "event", None):
        raise HTTPException(HTTPStatus.FORBIDDEN, detail="Orders only come from the system")
    try:
        orders.execute(id_user, payload)
    except BusyError:
        raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, detail="The account is busy") from None
