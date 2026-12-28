"""
What the user has earned.

Everything comes from the last reading.

"""

from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Query

from cumplo_accountant.business import profit
from cumplo_accountant.dependencies import CurrentLedger, CurrentState, CurrentUser
from cumplo_accountant.utils.constants import TIMEZONE

from . import freshness

router = APIRouter(prefix="/analytics")


@router.get("/profit")
def _get_profit(
    id_user: CurrentUser,
    state: CurrentState,
    ledger: CurrentLedger,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
) -> dict:
    """Get the profit between two dates, both included, or since the first credit."""
    entries = profit.get_entries(ledger.get_credits(id_user), ledger.get_losses(id_user))
    period = {"from": start, "to": end}
    return period | profit.add_up(entries, start, end).model_dump() | freshness.describe(state)


@router.get("/profit/monthly")
def _get_monthly_profit(id_user: CurrentUser, state: CurrentState, ledger: CurrentLedger) -> dict:
    """Get the profit of every month, the latest first, and its average."""
    today = datetime.now(TIMEZONE).date()
    months = profit.get_monthly(ledger.get_credits(id_user), ledger.get_losses(id_user), today)
    summary = profit.summarize(months).model_dump()
    return summary | {"months": [x.model_dump() for x in reversed(months)]} | freshness.describe(state)


@router.get("/return")
def _get_return(id_user: CurrentUser, state: CurrentState, ledger: CurrentLedger) -> dict:
    """Get the yearly return of the invested money, as a percentage and after every fee."""
    today = datetime.now(TIMEZONE).date()
    rate = profit.get_yearly_return(ledger.get_credits(id_user), ledger.get_losses(id_user), today)
    return {"yearly_return": None if rate is None else round(100 * rate, 2)} | freshness.describe(state)
