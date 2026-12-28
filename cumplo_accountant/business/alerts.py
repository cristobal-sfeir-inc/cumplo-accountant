"""
Announces received payments and the summary of each month.

The same alerts are announced on every reading for some days. Whoever sends them does it once, and uses the rest to try
again when WhatsApp refuses a message.

"""

from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta

from cumplo_common.models import MonthlySummary, PublicEvent, ReceivedPayment

from cumplo_accountant.business import portfolio, profit
from cumplo_accountant.models import Credit, Loss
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
        for payment in get_recent_payments(credits_, losses, now):
            self._announcer.announce(id_user, PublicEvent.PAYMENT_RECEIVED, payment)

        state = self._ledger.get_state(id_user)
        if not state or state.unread_credits:
            return  # NOTE: The profit would be incomplete
        if summary := get_summary(credits_, losses, now.astimezone(TIMEZONE).date()):
            self._announcer.announce(id_user, PublicEvent.PORTFOLIO_MONTHLY_SUMMARY, summary)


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
