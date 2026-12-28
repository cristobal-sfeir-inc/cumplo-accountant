"""
What a person has earned.

Pure functions.
- Profit is what was received minus the capital, the entry fees and the losses. Returned capital never counts.
- Everything is counted on the day when the money moved: an entry fee when it was charged, not when the credit ended.
- Rejected credits are ignored, because everything was returned. So are those that are still gathering investors.

"""

from collections.abc import Iterable
from datetime import date
from statistics import median
from typing import NamedTuple

from cumplo_common.finance import CashFlow, xirr
from cumplo_common.models.base_model import BaseModel

from cumplo_accountant.models import Credit, CreditStatus, Loss, Payment

MONTHS_IN_YEAR = 12


class Profit(BaseModel):
    """Profit of a period, and where it comes from."""

    total: int = 0
    ordinary_interest: int = 0
    late_interest: int = 0
    compensatory_interest: int = 0
    extra_capital: int = 0  # Capital returned above what was invested
    recovered: int = 0  # Capital of credits that had been marked as lost
    entry_fees: int = 0
    exit_fees: int = 0
    vat: int = 0
    tax: int = 0
    losses: int = 0


class MonthlyProfit(Profit):
    """Profit of a calendar month."""

    month: str


class ProfitSummary(BaseModel):
    """The most important figures."""

    this_month: int
    last_month: int
    last_12_months: int
    average_month: int | None  # Of every complete month since the first credit, including those with nothing
    median_month: int | None
    average_month_last_12: int | None


class Entry(NamedTuple):
    """Change in the profit on a given day."""

    date: date
    profit: Profit


def get_entries(credits_: Iterable[Credit], losses: dict[int, Loss]) -> list[Entry]:
    """List everything that changed the profit."""
    entries: list[Entry] = []
    for credit in credits_:
        if credit.status in {CreditStatus.PENDING, CreditStatus.REJECTED}:
            continue
        loss = losses.get(credit.id)
        if credit.entry_fee:
            entries.append(Entry(credit.invested_at, _build(entry_fees=credit.entry_fee)))
        if loss:
            entries.append(Entry(loss.date, _build(losses=loss.amount)))
        entries += _get_payment_entries(credit, loss)
    return entries


def add_up(entries: Iterable[Entry], start: date | None = None, end: date | None = None) -> Profit:
    """Add up the profit between two dates, both included."""
    chosen = [x.profit for x in entries if (not start or x.date >= start) and (not end or x.date <= end)]
    return Profit(**{name: sum(getattr(x, name) for x in chosen) for name in Profit.model_fields})


def get_monthly(credits_: Iterable[Credit], losses: dict[int, Loss], today: date) -> list[MonthlyProfit]:
    """Get the profit of every month since the first credit, including the current one and those with nothing."""
    credits_ = list(credits_)
    entries = get_entries(credits_, losses)
    if not (first := _get_first_day(credits_)):
        return []

    groups: dict[str, list[Entry]] = {month: [] for month in _list_months(first, today)}
    for entry in entries:
        # NOTE: The date of Cumplo may be ahead of ours for some hours
        groups[min(f"{entry.date:%Y-%m}", f"{today:%Y-%m}")].append(entry)
    return [MonthlyProfit(month=month, **add_up(group).model_dump()) for month, group in groups.items()]


def summarize(months: list[MonthlyProfit]) -> ProfitSummary:
    """
    Get the most important figures.

    The average leaves out the current month, which isn't complete.

    """
    totals = [x.total for x in months]
    current, complete = (totals[-1], totals[:-1]) if totals else (0, [])
    last_year = complete[-MONTHS_IN_YEAR:]
    return ProfitSummary(
        this_month=current,
        last_month=complete[-1] if complete else 0,
        last_12_months=sum(last_year),
        average_month=round(sum(complete) / len(complete)) if complete else None,
        median_month=round(median(complete)) if complete else None,
        average_month_last_12=round(sum(last_year) / len(last_year)) if last_year else None,
    )


def get_yearly_return(credits_: Iterable[Credit], losses: dict[int, Loss], today: date) -> float | None:
    """
    Get the yearly return of the invested money, where 0.1 is 10%.

    What is still owed counts as if it were returned today, without the interest that hasn't been received.

    """
    flows: list[CashFlow] = []
    for credit in credits_:
        if credit.status in {CreditStatus.PENDING, CreditStatus.REJECTED}:
            continue
        flows.append(CashFlow(credit.invested_at, -(credit.amount + credit.entry_fee)))
        flows += [CashFlow(x.date, x.received) for x in credit.payments]
        if credit.id not in losses:
            flows.append(CashFlow(today, credit.owed))
    return xirr([x for x in flows if x.amount])


def get_credit_profit(credit: Credit, loss: Loss | None) -> int:
    """Get what a credit has earned until now."""
    return add_up(get_entries([credit], {credit.id: loss} if loss else {})).total


def get_payment_profits(credit: Credit, loss: Loss | None) -> dict[int, int]:
    """Get what each payment has earned, by ID."""
    entries = _get_payment_entries(credit, loss)
    return {payment.id: entry.profit.total for payment, entry in zip(credit.payments, entries, strict=True)}


def _get_payment_entries(credit: Credit, loss: Loss | None) -> list[Entry]:
    """List the profit of each payment."""
    entries: list[Entry] = []
    returned = recovered = 0
    for payment in credit.payments:
        extra = max(0, returned + payment.capital - credit.amount) - max(0, returned - credit.amount)
        returned += payment.capital
        back = 0
        if loss and payment.paid_at > loss.marked_at:
            back = min(payment.capital - extra, loss.amount - recovered)
            recovered += back
        entries.append(Entry(payment.date, _read_payment(payment, extra, back)))
    return entries


def _read_payment(payment: Payment, extra: int, recovered: int) -> Profit:
    """
    Get the profit of a payment.

    The pesos lost by rounding go to the interest, so that everything adds up.

    """
    return _build(
        ordinary_interest=payment.ordinary_interest + payment.unexplained,
        late_interest=payment.late_interest,
        compensatory_interest=payment.compensatory_interest,
        extra_capital=extra,
        recovered=recovered,
        exit_fees=payment.exit_fee,
        vat=payment.vat,
        tax=payment.tax,
    )


def _build(  # noqa: PLR0913
    *,
    ordinary_interest: int = 0,
    late_interest: int = 0,
    compensatory_interest: int = 0,
    extra_capital: int = 0,
    recovered: int = 0,
    entry_fees: int = 0,
    exit_fees: int = 0,
    vat: int = 0,
    tax: int = 0,
    losses: int = 0,
) -> Profit:
    """Build a profit with its total."""
    earned = ordinary_interest + late_interest + compensatory_interest + extra_capital + recovered
    return Profit(
        total=earned - entry_fees - exit_fees - vat - tax - losses,
        ordinary_interest=ordinary_interest,
        late_interest=late_interest,
        compensatory_interest=compensatory_interest,
        extra_capital=extra_capital,
        recovered=recovered,
        entry_fees=entry_fees,
        exit_fees=exit_fees,
        vat=vat,
        tax=tax,
        losses=losses,
    )


def _get_first_day(credits_: list[Credit]) -> date | None:
    """Get when the first credit that wasn't rejected was invested in."""
    return min((x.invested_at for x in credits_ if x.status is not CreditStatus.REJECTED), default=None)


def _list_months(first: date, last: date) -> list[str]:
    """List every calendar month between two dates."""
    start, end = first.year * MONTHS_IN_YEAR + first.month - 1, last.year * MONTHS_IN_YEAR + last.month - 1
    return [f"{x // MONTHS_IN_YEAR}-{x % MONTHS_IN_YEAR + 1:02}" for x in range(start, end + 1)]
