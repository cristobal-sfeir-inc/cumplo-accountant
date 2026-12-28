import random
from datetime import UTC, date, datetime, timedelta

import pytest

from cumplo_accountant.business import profit
from cumplo_accountant.models import Credit, CreditDetail, CreditStatus, Loss, Payment

TODAY = date(2027, 3, 15)


def pay(  # noqa: PLR0913, PLR0917
    at: date | datetime, capital: int = 0, interest: int = 0, late: int = 0, fee: int = 0, tax: int = 0
) -> Payment:
    at = at if isinstance(at, datetime) else datetime(at.year, at.month, at.day, tzinfo=UTC)
    received = capital + interest + late - fee - tax
    return Payment(
        id=random.getrandbits(32), paid_at=at, received=received, capital=capital, ordinary_interest=interest,
        late_interest=late, compensatory_interest=0, exit_fee=fee, vat=0, tax=tax,
    )  # fmt: skip


def build(
    *payments: Payment,
    id_: int = 1,
    status: str = "PAID",
    fee: int = 0,
    amount: int = 100_000,
    at: date = date(2027, 1, 4),
) -> Credit:
    outstanding = amount - sum(x.capital for x in payments)
    detail = CreditDetail(payments=list(payments), entry_fee=fee)
    return Credit(
        id=id_, id_operation=id_, borrower="B", product="P", invested_at=at, amount=amount, outstanding=outstanding,
        status=CreditStatus(status), detail=detail,
    )  # fmt: skip


def get_totals(credits_: list[Credit], losses: dict[int, Loss] | None = None) -> dict[str, int]:
    return {x.month: x.total for x in profit.get_monthly(credits_, losses or {}, TODAY)}


def test_every_part() -> None:
    """Should subtract every fee, the entry one when it was charged, and never count the capital."""
    credit = build(pay(date(2027, 2, 1), 100_000, 5_000, late=300, fee=500, tax=100), fee=800)
    assert get_totals([credit]) == {"2027-01": -800, "2027-02": 4_700, "2027-03": 0}
    assert profit.get_credit_profit(credit, None) == 3_900


def test_installments_and_partial_payments() -> None:
    """Should count each payment in its month, although the credit continues."""
    credit = build(pay(date(2027, 1, 31), 30_000, 1_000), pay(date(2027, 2, 28), 10_000, 500), status="OVERDUE")
    assert get_totals([credit]) == {"2027-01": 1_000, "2027-02": 500, "2027-03": 0}


@pytest.mark.parametrize(
    ("at", "month"),
    [
        (datetime(2026, 12, 31, 23, 59, tzinfo=UTC), "2026-12"),
        (datetime(2027, 1, 1, 0, 0, tzinfo=UTC), "2027-01"),
        (datetime(2026, 6, 1, 0, 0, tzinfo=UTC), "2026-06"),
        (datetime.fromisoformat("2026-05-31T20:00:00-04:00"), "2026-06"),
        (datetime.fromisoformat("2026-12-31T21:00:00-03:00"), "2027-01"),
    ],
)
def test_month_of_a_payment(at: datetime, month: str) -> None:
    """Should use the date that Cumplo shows, in summer and in winter."""
    totals = get_totals([build(pay(at, 100_000, 5_000), at=date(2026, 5, 1))])
    assert {k for k, v in totals.items() if v} == {month}


def test_extra_capital() -> None:
    """Should count only what exceeds the investment."""
    credit = build(pay(date(2027, 2, 1), 60_000, 100), pay(date(2027, 2, 9), 42_000, 100), pay(date(2027, 3, 1), 1_000))
    assert get_totals([credit]) == {"2027-01": 0, "2027-02": 2_200, "2027-03": 1_000}


def test_ignored_credits() -> None:
    """Should ignore what was rejected or hasn't started."""
    credits_ = [build(status="REJECTED", fee=500), build(status="PENDING", fee=500)]
    assert not profit.get_entries(credits_, {})
    assert profit.get_yearly_return(credits_, {}, TODAY) is None


def test_loss() -> None:
    """Should count what was owed when it was marked, and give it back when it's received or undone."""
    marked = datetime(2027, 2, 10, tzinfo=UTC)
    loss = {1: Loss(id_credit=1, amount=70_000, marked_at=marked)}
    before = pay(date(2027, 2, 1), 30_000, 1_000)
    credit = build(before, status="OVERDUE")
    assert get_totals([credit], loss) == {"2027-01": 0, "2027-02": -69_000, "2027-03": 0}

    credit = build(before, pay(date(2027, 3, 1), 20_000, 200), status="OVERDUE")
    assert get_totals([credit], loss) == {"2027-01": 0, "2027-02": -69_000, "2027-03": 20_200}
    credit = build(before, pay(date(2027, 3, 1), 70_000, 200))
    assert profit.get_credit_profit(credit, loss[1]) == profit.get_credit_profit(credit, None) == 1_200


def test_average() -> None:
    """Should count the months with nothing, and leave out the current one."""
    credit = build(
        pay(date(2026, 11, 5), 0, 900), pay(date(2027, 2, 5), 0, 600), pay(date(2027, 3, 5), 0, 77),
        at=date(2026, 9, 9), status="ACTIVE",
    )  # fmt: skip
    summary = profit.summarize(profit.get_monthly([credit], {}, TODAY))
    assert (summary.this_month, summary.last_month, summary.last_12_months) == (77, 600, 1_500)
    assert (summary.average_month, summary.median_month) == (250, 0)


def test_nothing() -> None:
    """Should answer without errors to somebody new."""
    summary = profit.summarize(profit.get_monthly([], {}, TODAY))
    assert (summary.this_month, summary.average_month) == (0, None)
    first_day = [build(status="ACTIVE", at=TODAY)]
    assert profit.summarize(profit.get_monthly(first_day, {}, TODAY)).average_month is None
    assert profit.get_yearly_return(first_day, {}, TODAY) is None


def test_yearly_return() -> None:
    """Should match the formula of a spreadsheet."""
    year = [build(pay(date(2027, 1, 4), 100_000, 12_000), at=date(2026, 1, 4), fee=1_000)]
    assert profit.get_yearly_return(year, {}, TODAY) == pytest.approx(112_000 / 101_000 - 1, abs=1e-6)
    open_ = [build(at=date(2026, 3, 15), status="ACTIVE")]
    assert profit.get_yearly_return(open_, {}, TODAY) == pytest.approx(0, abs=1e-6)
    lost = {1: Loss(id_credit=1, amount=100_000, marked_at=datetime(2027, 1, 1, tzinfo=UTC))}
    assert profit.get_yearly_return(open_, lost, TODAY) is None


@pytest.mark.parametrize("seed", range(300))
def test_invented_portfolios(seed: int) -> None:  # noqa: PLR0914
    """Should always add up, and match the money that came and went."""
    chance = random.Random(seed)  # noqa: S311
    credits_, losses = [], {}
    for id_ in range(chance.randint(1, 25)):
        amount, start = chance.randint(100_000, 9_000_000), date(2021, 7, 1) + timedelta(chance.randint(0, 1_900))
        left, payments = amount, []
        for _ in range(chance.randint(0, 5)):
            capital = chance.randint(0, left)
            left -= capital
            when = min(start + timedelta(chance.randint(1, 400)), TODAY)
            payments.append(
                pay(when, capital, chance.randint(0, 90_000), chance.randint(0, 9_000), chance.randint(0, 900))
            )
        payments.sort(key=lambda x: x.paid_at)
        status = "PAID" if not left else chance.choice(["ACTIVE", "OVERDUE"])
        credits_.append(build(*payments, id_=id_, status=status, fee=chance.randint(0, 9_000), amount=amount, at=start))
        if left and chance.random() < 0.3:
            losses[id_] = Loss(id_credit=id_, amount=left, marked_at=datetime(2027, 3, 15, 15, tzinfo=UTC))

    months = profit.get_monthly(credits_, losses, TODAY)
    total = profit.add_up(profit.get_entries(credits_, losses))
    assert sum(x.total for x in months) == total.total
    cash = sum(x.received for c in credits_ for x in c.payments) - sum(c.amount + c.entry_fee for c in credits_)
    owed = sum(c.owed for c in credits_ if c.id not in losses)
    assert total.total == cash + owed
    assert len({x.month for x in months}) == len(months)
    middle = date(2024, 5, 17)
    entries = profit.get_entries(credits_, losses)
    halves = profit.add_up(entries, end=middle).total + profit.add_up(entries, start=middle + timedelta(1)).total
    assert halves == total.total
