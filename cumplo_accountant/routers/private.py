"""Private routes: endpoints that only the system calls, through Pub/Sub."""

from http import HTTPStatus
from logging import getLogger

from cumplo_common.dependencies import is_admin
from fastapi import APIRouter, Depends

from cumplo_accountant.business.sync import Outcome
from cumplo_accountant.dependencies import CurrentAlerts, CurrentQueue, CurrentSynchronizer, CurrentUser, CurrentVault

logger = getLogger(__name__)

router = APIRouter(prefix="/sync")


@router.post("/all", status_code=HTTPStatus.NO_CONTENT, dependencies=[Depends(is_admin)])
def _request_all(vault: CurrentVault, queue: CurrentQueue) -> None:
    """Request the reading of every connected account, each one apart."""
    for id_user in (users := vault.list_valid()):
        queue.add(id_user)
    logger.info(f"Requested the reading of {len(users)} accounts")


@router.post("", status_code=HTTPStatus.NO_CONTENT)
def _sync(id_user: CurrentUser, synchronizer: CurrentSynchronizer, queue: CurrentQueue, alerts: CurrentAlerts) -> None:
    """
    Read the account of the user in the event.

    It succeeds even if Cumplo fails, because the next hour tries again and repeating it sooner would add logins.

    """
    outcome = synchronizer.run(id_user)
    logger.info(f"Reading of {id_user} ended: {outcome}")
    if outcome is Outcome.PARTIAL:
        queue.add(id_user)
    if outcome is Outcome.COMPLETE:
        try:
            alerts.run(id_user)
        except Exception:
            logger.exception(f"Couldn't announce the alerts of {id_user}. The next reading tries again")
