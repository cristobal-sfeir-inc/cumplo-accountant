"""Credits in which the user invested."""

from datetime import UTC, datetime
from http import HTTPStatus

from fastapi import APIRouter, HTTPException

from cumplo_accountant.business import profit
from cumplo_accountant.dependencies import CurrentLedger, CurrentState, CurrentUser
from cumplo_accountant.models import Credit, CreditStatus, Loss

from . import freshness

router = APIRouter(prefix="/investments")


def _describe(credit: Credit, loss: Loss | None) -> dict:
    """Describe a credit, with the capital that is really owed."""
    data = credit.json(exclude={"outstanding", "outdated", "unreadable", "detail"})
    earned = profit.get_credit_profit(credit, loss)
    return data | {
        "owed": round(credit.owed),
        "profit": earned,
        "marked_as_lost": loss.json(exclude={"id_credit"}) if loss else None,
    }


def _find(ledger: CurrentLedger, id_user: str, id_credit: int) -> Credit:
    """Get a credit of the user."""
    if not (credit := ledger.get_credit(id_user, id_credit)):
        raise HTTPException(HTTPStatus.NOT_FOUND)
    return credit


@router.get("")
def _get_investments(
    id_user: CurrentUser, state: CurrentState, ledger: CurrentLedger, status: CreditStatus | None = None
) -> dict:
    """Get the credits, the latest first."""
    losses = ledger.get_losses(id_user)
    credits_ = [x for x in ledger.get_credits(id_user) if status in {None, x.status}]
    credits_.sort(key=lambda x: (x.invested_at, x.id), reverse=True)
    return {"investments": [_describe(x, losses.get(x.id)) for x in credits_]} | freshness.describe(state)


@router.get("/{id_credit}")
def _get_investment(id_credit: int, id_user: CurrentUser, state: CurrentState, ledger: CurrentLedger) -> dict:
    """Get a credit with its installments, payments, fees and history."""
    credit = _find(ledger, id_user, id_credit)
    detail = credit.detail.json() if credit.detail else {}
    return _describe(credit, ledger.get_losses(id_user).get(id_credit)) | detail | freshness.describe(state)


@router.post("/{id_credit}/loss", status_code=HTTPStatus.CREATED)
def _mark_as_lost(id_credit: int, id_user: CurrentUser, ledger: CurrentLedger) -> dict:
    """
    Mark a credit as lost, for the capital that is owed today.

    Marking it again changes nothing.

    """
    credit = _find(ledger, id_user, id_credit)
    if loss := ledger.get_losses(id_user).get(id_credit):
        return loss.json()
    if not credit.owed:
        raise HTTPException(HTTPStatus.CONFLICT, detail="Nothing is owed from this credit")

    loss = Loss(id_credit=id_credit, amount=round(credit.owed), marked_at=datetime.now(UTC))
    ledger.save_loss(id_user, loss)
    return loss.json()


@router.delete("/{id_credit}/loss", status_code=HTTPStatus.NO_CONTENT)
def _unmark_as_lost(id_credit: int, id_user: CurrentUser, ledger: CurrentLedger) -> None:
    """Undo the mark of a credit."""
    _find(ledger, id_user, id_credit)
    ledger.delete_loss(id_user, id_credit)
