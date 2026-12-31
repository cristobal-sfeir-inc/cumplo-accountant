"""
Announces what somebody holds, new investments, received payments and the summary of each month.

The same alerts are announced on every reading for some days. Whoever sends them does it once, and uses the rest to try
again when WhatsApp refuses a message.

"""

from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta

from cumplo_common.models import (
    CreatedInvestment,
    Holding,
    Holdings,
    MonthlySummary,
    PrivateEvent,
    PublicEvent,
    ReceivedPayment,
)

from cumplo_accountant.business import portfolio, profit
from cumplo_accountant.models import Credit, CreditStatus, Estimate, Loss, PortfolioState
from cumplo_accountant.ports import Announcer, Ledger
from cumplo_accountant.utils.constants import TIMEZONE

ANNOUNCED_FOR = timedelta(days=3)
MAX_AGE = timedelta(days=7)  # NOTE: So that readings that resume after a long failure don't announce old payments
SUMMARY_DAYS = 3


class AlertService:
    """Decides what to announce after a reading."""

    def __init__(
        self, ledger: Ledger, announcer: Announcer, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self._ledger = ledger
        self._announcer = announcer
        self._clock = clock

    def run(self, id_user: str) -> None:
        """Announce what's recent."""
        credits_, losses, now = self._ledger.get_credits(id_user), self._ledger.get_losses(id_user), self._clock()
        state = self._ledger.get_state(id_user)
        if state and (holdings := get_holdings(credits_, state)):
            self._announcer.announce(id_user, PrivateEvent.PORTFOLIO_UPDATED, holdings)

        for investment in get_new_investments(credits_, now):
            self._announcer.announce(id_user, PublicEvent.INVESTMENT_CREATED, investment)

        for payment in get_recent_payments(credits_, losses, now):
            self._announcer.announce(id_user, PublicEvent.PAYMENT_RECEIVED, payment)

        if not state or state.unread_credits:
            return  # NOTE: The profit would be incomplete
        if summary := get_summary(credits_, losses, now.astimezone(TIMEZONE).date()):
            self._announcer.announce(id_user, PublicEvent.PORTFOLIO_MONTHLY_SUMMARY, summary)


def get_holdings(credits_: Iterable[Credit], state: PortfolioState) -> Holdings | None:
    """
    Get the available money and the open investments.

    Those that are still gathering investors count, because their money is already committed.

    """
    if not state.snapshot or not state.as_of:
        return None
    return Holdings(
        as_of=state.as_of,
        reconciled=state.reconciled,
        balance=state.snapshot.balance,
        investments=[
            Holding(
                id_funding_request=x.id_operation,
                borrower=x.borrower,
                payer=x.payer,
                capital=x.amount if x.status is CreditStatus.PENDING else round(x.owed),
            )
            for x in credits_
            if not x.status.is_final
        ],
    )


def get_new_investments(credits_: Iterable[Credit], now: datetime) -> list[CreatedInvestment]:
    """
    Get the investments that appeared in the latest days, once it is known what they will earn.

    Those of the first reading never count.

    """
    recent = [
        x
        for x in credits_
        if x.appeared_at
        and now - x.appeared_at <= ANNOUNCED_FOR
        and x.is_profit_known
        and x.status is not CreditStatus.REJECTED
    ]
    created: list[CreatedInvestment] = []
    for credit in sorted(recent, key=lambda x: x.id):
        expected = get_expected(credit)
        created.append(
            CreatedInvestment(
                id=credit.id,
                borrower=credit.borrower,
                amount=credit.amount,
                profit=expected.profit,
                days=max(0, (expected.due_date - credit.invested_at).days),
            )
        )
    return created


def get_expected(credit: Credit) -> Estimate:
    """Get what a credit will earn, from its schedule when there is one."""
    if not credit.installments and credit.estimate:
        return credit.estimate
    received = sum(x.net_amount for x in credit.installments)
    return Estimate(
        profit=received - credit.amount - credit.entry_fee, due_date=max(x.due_date for x in credit.installments)
    )


def get_recent_payments(credits_: Iterable[Credit], losses: dict[int, Loss], now: datetime) -> list[ReceivedPayment]:
    """
    Get the payments that appeared in the latest days.

    Those of the first reading never count.

    """
    found: list[ReceivedPayment] = []
    for credit in credits_:
        profits = profit.get_payment_profits(credit, losses.get(credit.id))
        for payment in credit.payments:
            if not payment.seen_at or now - payment.seen_at > ANNOUNCED_FOR:
                continue
            if payment.seen_at - payment.paid_at > MAX_AGE:
                continue
            found.append(
                ReceivedPayment(
                    id=payment.id,
                    id_credit=credit.id,
                    borrower=credit.borrower,
                    date=payment.date,
                    received=payment.received,
                    profit=profits[payment.id],
                    pending=max(0, round(credit.owed)),
                )
            )
    return sorted(found, key=lambda x: (x.date, x.id))


def get_summary(credits_: list[Credit], losses: dict[int, Loss], today: date) -> MonthlySummary | None:
    """Get the summary of the previous month, only during the first days of the next one."""
    months = profit.get_monthly(credits_, losses, today)
    if today.day > SUMMARY_DAYS or len(months) < 2:  # noqa: PLR2004
        return None
    last, owed = months[-2], portfolio.get_owed(credits_, losses, today)
    return MonthlySummary(
        id=int(last.month.replace("-", "")),
        profit=last.total,
        average=profit.summarize(months).average_month,
        to_receive=owed.cash_to_come,
        late=owed.cash_late,
    )
