"""
What a person has and is owed.

Pure functions.

"""

from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import date

from cumplo_common.models.base_model import BaseModel

from cumplo_accountant.models import Credit, CreditStatus, Installment, Loss


class Owed(BaseModel):
    """Money that hasn't been received."""

    capital: int  # Not returned yet, without interest
    capital_on_time: int
    capital_late: int
    cash_to_come: int  # With interest, after fees and partial payments
    cash_on_time: int
    cash_late: int  # From installments that are past their due date
    credits_on_time: int
    credits_late: int
    credits_without_schedule: int  # Their capital is included above, but not their cash
    capital_marked_as_lost: int  # Not included in the rest


class ExpectedMonth(BaseModel):
    """Cash expected in a month."""

    month: str
    amount: int
    installments: int


class Cashflow(BaseModel):
    """Cash expected in the future."""

    late: int
    months: list[ExpectedMonth]


class Share(BaseModel):
    """Part of the owed capital that depends on something."""

    name: str
    capital: int
    percentage: float
    credits: int


class Exposure(BaseModel):
    """How the owed capital is distributed."""

    borrowers: list[Share]
    payers: list[Share]
    products: list[Share]


def get_owed(credits_: Iterable[Credit], losses: dict[int, Loss], today: date) -> Owed:
    """Calculate what is owed, leaving out what was marked as lost."""
    every = [x for x in credits_ if x.status.is_open]
    open_ = [x for x in every if x.id not in losses]
    late = [x for x in open_ if x.status is CreditStatus.OVERDUE]
    capital, capital_late = round(sum(x.owed for x in open_)), round(sum(x.owed for x in late))
    unpaid = _get_unpaid(open_)
    cash_late = sum(x.pending for x in unpaid if x.due_date < today)
    cash = sum(x.pending for x in unpaid)
    return Owed(
        capital=capital,
        capital_on_time=capital - capital_late,
        capital_late=capital_late,
        cash_to_come=cash,
        cash_on_time=cash - cash_late,
        cash_late=cash_late,
        credits_on_time=len(open_) - len(late),
        credits_late=len(late),
        credits_without_schedule=len([x for x in open_ if not _get_unpaid([x])]),
        capital_marked_as_lost=round(sum(x.owed for x in every if x.id in losses)),
    )


def get_cashflow(credits_: Iterable[Credit], losses: dict[int, Loss], today: date) -> Cashflow:
    """Calculate the cash expected in each month, with what is past its due date apart."""
    unpaid = _get_unpaid(x for x in credits_ if x.status.is_open and x.id not in losses)
    months: dict[str, list[int]] = defaultdict(list)
    for installment in unpaid:
        if installment.due_date >= today:
            months[f"{installment.due_date:%Y-%m}"].append(installment.pending)
    return Cashflow(
        late=sum(x.pending for x in unpaid if x.due_date < today),
        months=[ExpectedMonth(month=k, amount=sum(v), installments=len(v)) for k, v in sorted(months.items())],
    )


def get_exposure(credits_: Iterable[Credit], losses: dict[int, Loss]) -> Exposure:
    """Calculate how much of the owed capital depends on each borrower, payer and product."""
    open_ = [x for x in credits_ if x.status.is_open and x.id not in losses]
    return Exposure(
        borrowers=_share(open_, lambda x: x.borrower),
        payers=_share(open_, lambda x: x.payer),
        products=_share(open_, lambda x: x.product),
    )


def _get_unpaid(credits_: Iterable[Credit]) -> list[Installment]:
    """Get the installments that haven't been completely received."""
    return [i for x in credits_ if x.detail for i in x.detail.installments if not i.is_paid]


def _share(credits_: list[Credit], get_name: Callable[[Credit], str | None]) -> list[Share]:
    """Group the owed capital, the largest first."""
    groups: dict[str, list[float]] = defaultdict(list)
    for credit in credits_:
        groups[get_name(credit) or "Unknown"].append(credit.owed)
    total = sum(x.owed for x in credits_)
    shares = [
        Share(
            name=name,
            capital=round(sum(amounts)),
            percentage=round(100 * sum(amounts) / total, 1) if total else 0,
            credits=len(amounts),
        )
        for name, amounts in groups.items()
    ]
    return sorted(shares, key=lambda x: (-x.capital, x.name))
