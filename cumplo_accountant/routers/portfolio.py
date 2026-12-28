"""
What the user has and is owed.

Everything comes from the last reading.

"""

from datetime import UTC, date, datetime, timedelta

from fastapi import APIRouter, HTTPException, Response
from starlette.status import HTTP_202_ACCEPTED, HTTP_404_NOT_FOUND

from cumplo_accountant.business import portfolio, profit
from cumplo_accountant.dependencies import CurrentLedger, CurrentQueue, CurrentState, CurrentUser
from cumplo_accountant.utils.constants import TIMEZONE

from . import freshness

REFRESH_INTERVAL = timedelta(minutes=5)

router = APIRouter()


def _get_today() -> date:
    """Get the current date in Chile."""
    return datetime.now(TIMEZONE).date()


@router.get("/portfolio")
def _get_portfolio(id_user: CurrentUser, state: CurrentState, ledger: CurrentLedger) -> dict:
    """Get everything important in one call."""
    credits_, losses, today = ledger.get_credits(id_user), ledger.get_losses(id_user), _get_today()
    owed = portfolio.get_owed(credits_, losses, today)
    earned = profit.summarize(profit.get_monthly(credits_, losses, today))
    return _get_money(state) | {"owed": owed.json(), "profit": earned.model_dump()} | freshness.describe(state)


@router.get("/balance")
def _get_balance(state: CurrentState) -> dict:
    """Get the money that isn't invested."""
    money = _get_money(state)
    fields = ("balance", "in_transit", "other_currencies")
    return {k: money[k] for k in fields} | freshness.describe(state)


@router.get("/portfolio/owed")
def _get_owed(id_user: CurrentUser, state: CurrentState, ledger: CurrentLedger) -> dict:
    """Get the money that hasn't been received."""
    owed = portfolio.get_owed(ledger.get_credits(id_user), ledger.get_losses(id_user), _get_today())
    return owed.json() | freshness.describe(state)


@router.get("/portfolio/cashflow")
def _get_cashflow(id_user: CurrentUser, state: CurrentState, ledger: CurrentLedger) -> dict:
    """Get the cash expected in each month."""
    cashflow = portfolio.get_cashflow(ledger.get_credits(id_user), ledger.get_losses(id_user), _get_today())
    return cashflow.json() | freshness.describe(state)


@router.get("/portfolio/exposure")
def _get_exposure(id_user: CurrentUser, state: CurrentState, ledger: CurrentLedger) -> dict:
    """Get how the owed capital is distributed."""
    exposure = portfolio.get_exposure(ledger.get_credits(id_user), ledger.get_losses(id_user))
    return exposure.json() | freshness.describe(state)


@router.post("/portfolio/refresh", status_code=HTTP_202_ACCEPTED)
def _refresh(id_user: CurrentUser, ledger: CurrentLedger, queue: CurrentQueue, response: Response) -> dict:
    """Request a new reading, at most once every five minutes."""
    if not ledger.get_state(id_user):
        raise HTTPException(HTTP_404_NOT_FOUND, detail="There's no Cumplo account connected")
    if not ledger.request(id_user, datetime.now(UTC), REFRESH_INTERVAL):
        response.status_code = 200
        return {"detail": "It was already requested less than five minutes ago"}
    queue.add(id_user)
    return {"detail": "Requested. It takes about a minute"}


@router.get("/movements")
def _get_movements(id_user: CurrentUser, state: CurrentState, ledger: CurrentLedger) -> dict:
    """Get every movement since the first reading, the latest first."""
    movements = sorted(ledger.get_movements(id_user), key=lambda x: (x.at, x.id), reverse=True)
    return {"movements": [x.json() for x in movements]} | freshness.describe(state)


def _get_money(state: CurrentState) -> dict:
    """Get the totals that Cumplo reports."""
    snapshot = state.snapshot
    assert snapshot, "A portfolio with a date always has its totals"
    return {
        "balance": snapshot.balance,
        "in_transit": snapshot.in_transit,
        "invested": round(snapshot.invested),
        "tokens": snapshot.tokens,
        "total": round(snapshot.total),
        "other_currencies": snapshot.other_currencies,
    }
