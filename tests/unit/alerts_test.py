from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from cumplo_common.models import (
    BaseModel,
    CreatedInvestment,
    Holdings,
    MonthlySummary,
    PrivateEvent,
    PublicEvent,
    ReceivedPayment,
)

from cumplo_accountant.business.alerts import AlertService, get_summary
from cumplo_accountant.business.sync import Outcome
from tests.conftest import USER, System
from tests.fake_cumplo import installment, payment
from tests.unit.profit_test import build, pay

DAY = 24 * 60 * 60


class Announcements:
    """Everything that was announced, as it travels."""

    def __init__(self, system: System) -> None:
        self.received: list[tuple[PrivateEvent | PublicEvent, BaseModel]] = []
        self._system = system
        self._service = AlertService(system.ledger, self, system.clock)

    def announce(self, id_user: str, event: PrivateEvent | PublicEvent, content: BaseModel) -> None:
        assert id_user == USER
        self.received.append((event, event.model.model_validate(content.json())))  # pyright: ignore[reportArgumentType]

    def read(self) -> list[int]:
        """Read the account, and get the IDs of the announced payments."""
        self.received.clear()
        assert self._system.sync.run(USER) is Outcome.COMPLETE
        self._service.run(USER)
        return [x.id for _, x in self.received if isinstance(x, ReceivedPayment)]

    @property
    def investments(self) -> list[CreatedInvestment]:
        """Get the new investments announced in the latest reading."""
        return [x for _, x in self.received if isinstance(x, CreatedInvestment)]


@pytest.fixture
def announcements(system: System) -> Announcements:
    system.clock.now = datetime(2027, 1, 14, 12, tzinfo=UTC)
    return Announcements(system)


def test_first_reading(system: System, announcements: Announcements) -> None:
    """Should never announce what was there before connecting the account, even if it's from today."""
    system.cumplo.add(1, "PAGADA", payments=[payment(1, 100_000, 5_000, at="2027-01-14")])
    system.connect()
    assert announcements.read() == announcements.read() == []


def test_first_reading_with_many_credits(system: System, announcements: Announcements) -> None:
    """Should announce no investment that was there before connecting the account."""
    for id_ in range(1, 401):
        system.cumplo.add(id_, "PAGADA" if id_ % 4 else "ACTIVADA")
    system.connect()
    rounds = 1
    while system.sync.run(USER) is Outcome.PARTIAL:  # NOTE: There are too many for a single reading
        rounds += 1
    assert rounds > 1
    for _ in range(2):
        announcements.read()
        assert announcements.investments == []


def test_new_investments(system: System, announcements: Announcements) -> None:
    """Should announce each one for three days, even two in the same funding request."""
    system.cumplo.add(1)
    system.connect()
    announcements.read()

    schedule = [installment(1, "2027-02-13", 50_000, 53_000), installment(2, "2027-03-15", 50_000, 52_000)]
    for id_ in (2, 3):
        system.cumplo.add(id_, amount=100_000, installments=schedule, operation=9, fecha="2027-01-14")
    announcements.read()
    first, second = announcements.investments
    assert (first.id, first.borrower, first.amount, first.profit, first.days) == (2, "Borrower", 100_000, 4_500, 60)
    assert second.id == 3

    for days, expected in ((2, 2), (2, 0)):
        system.clock.advance(days * DAY)
        announcements.read()
        assert len(announcements.investments) == expected


def test_investment_without_schedule(system: System, announcements: Announcements) -> None:
    """Should wait for it, however long it takes, and then announce it for three days."""
    system.connect()
    announcements.read()
    system.cumplo.add(1, "RECAUDACION")
    system.cumplo.details[1]["cronograma_retornos"]["items"] = []
    for _ in range(3):
        announcements.read()
        assert announcements.investments == []
        system.clock.advance(2 * DAY)

    system.cumplo.add(1)
    announcements.read()
    assert [x.id for x in announcements.investments] == [1]
    system.clock.advance(2 * DAY)
    announcements.read()
    assert [x.id for x in announcements.investments] == [1]
    system.clock.advance(2 * DAY)
    announcements.read()
    assert announcements.investments == []


def test_investment_that_is_gathering_investors(system: System, announcements: Announcements) -> None:
    """Should announce what Cumplo simulates at once, and nothing else when the credit starts."""
    system.connect()
    announcements.read()
    system.cumplo.offer(1001, fecha_vencimiento="2027-02-13T00:00:00.000Z")
    system.cumplo.add(1, "RECAUDACION", fecha="2027-01-14")
    system.cumplo.details[1]["cronograma_retornos"]["items"] = []
    announcements.read()
    [announced] = announcements.investments
    assert (announced.id, announced.amount, announced.profit, announced.days) == (1, 100_000, 5_000, 30)
    announcements.read()
    assert system.cumplo.requests["simulation"] == 1

    system.clock.advance(4 * DAY)
    del system.cumplo.opportunities[1001]
    system.cumplo.add(1)
    announcements.read()
    assert announcements.investments == []


def test_simulator_that_fails(system: System, announcements: Announcements) -> None:
    """Should finish the reading, and try again in the next one."""
    system.connect()
    announcements.read()
    system.cumplo.offer(1001)
    system.cumplo.add(1, "RECAUDACION")
    system.cumplo.details[1]["cronograma_retornos"]["items"] = []
    system.cumplo.failures["simulation"] = lambda _: httpx.Response(500)
    assert system.sync.run(USER) is Outcome.COMPLETE
    announcements.read()
    assert announcements.investments == []
    del system.cumplo.failures["simulation"]
    announcements.read()
    assert [x.id for x in announcements.investments] == [1]


def test_rejected_investment(system: System, announcements: Announcements) -> None:
    """Should not announce what never started."""
    system.connect()
    announcements.read()
    system.cumplo.add(1, "RECHAZADA", installments=[installment(1, "2027-02-13", 100_000, 105_000)])
    announcements.read()
    assert announcements.investments == []


def test_new_payments(system: System, announcements: Announcements) -> None:
    """Should announce each new payment for three days, although the credit continues."""
    old = payment(1, 20_000, 1_000, at="2027-01-13")
    system.cumplo.add(1, payments=[old])
    system.connect()
    assert announcements.read() == []

    new = [payment(x, 20_000, 1_000, at="2027-01-14") for x in (2, 3)]
    system.cumplo.add(1, payments=[old, *new])
    assert announcements.read() == [2, 3]
    event, content = announcements.received[1]
    assert event is PublicEvent.PAYMENT_RECEIVED
    assert isinstance(content, ReceivedPayment)
    assert (content.id_credit, content.date) == (1, date(2027, 1, 14))
    assert content.profit == content.received - 20_000

    system.clock.advance(2 * DAY)
    assert announcements.read() == [2, 3]
    system.clock.advance(2 * DAY)
    assert announcements.read() == []


def test_old_payments_after_a_long_failure(system: System, announcements: Announcements) -> None:
    """Should not announce what was received long ago."""
    system.cumplo.add(1)
    system.connect()
    announcements.read()
    system.clock.advance(30 * DAY)
    system.cumplo.add(1, payments=[payment(1, 20_000, 1_000, at="2027-01-20"), payment(2, 9, 1, at="2027-02-12")])
    assert announcements.read() == [2]


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (datetime(2027, 2, 1, 2, 59, tzinfo=UTC), None),  # NOTE: In Chile it's still January
        (datetime(2027, 2, 1, 3, 0, tzinfo=UTC), 202701),
        (datetime(2027, 2, 3, 23, 0, tzinfo=UTC), 202701),
        (datetime(2027, 2, 4, 12, 0, tzinfo=UTC), None),
    ],
)
def test_day_of_the_summary(system: System, announcements: Announcements, now: datetime, expected: int | None) -> None:
    """Should announce the previous month on the first three days, in Chile's time."""
    system.cumplo.add(1, "PAGADA", payments=[payment(1, 100_000, 5_000, at="2026-12-10")])
    system.connect()
    announcements.read()
    system.clock.advance((now - system.clock.now).total_seconds())
    announcements.read()
    assert [x.id for _, x in announcements.received if isinstance(x, MonthlySummary)] == (
        [expected] if expected else []
    )


def test_summary() -> None:
    """Should show the previous month, although it had nothing."""
    credits_ = [build(pay(date(2026, 11, 5), 100_000, 900), at=date(2026, 10, 9))]
    summary = get_summary(credits_, {}, date(2027, 1, 1))
    assert summary
    assert (summary.id, summary.profit, summary.average, summary.to_receive, summary.late) == (202612, 0, 300, 0, 0)
    assert get_summary([], {}, date(2027, 1, 1)) is None
    assert get_summary([build(at=date(2027, 1, 1), status="ACTIVE")], {}, date(2027, 1, 1)) is None


def test_no_summary_while_something_is_unread(system: System, announcements: Announcements) -> None:
    """Should wait, because the profit would be incomplete."""
    system.cumplo.add(1, "PAGADA", payments=[payment(1, 100_000, 5_000, at="2026-12-10")])
    system.connect()
    system.clock.now = datetime(2027, 2, 1, 12, tzinfo=UTC) - timedelta(seconds=1)
    announcements.read()
    assert any(isinstance(x, MonthlySummary) for _, x in announcements.received)
    system.ledger.update_state(USER, unread_credits=1)
    announcements.received.clear()
    AlertService(system.ledger, announcements, system.clock).run(USER)
    assert not any(isinstance(x, MonthlySummary) for _, x in announcements.received)


def test_holdings(system: System, announcements: Announcements) -> None:
    """Should tell what is open or committed, and never what ended."""
    system.cumplo.add(1, "PAGADA", payments=[payment(1, 100_000, 5_000)])
    system.cumplo.add(2, outstanding=60_000)
    system.cumplo.add(3, "MORA")
    system.cumplo.add(4, "RECAUDACION")
    system.cumplo.add(5, "RECHAZADA")
    system.connect()
    announcements.read()
    event, holdings = announcements.received[0]
    assert event is PrivateEvent.PORTFOLIO_UPDATED
    assert isinstance(holdings, Holdings)
    assert (holdings.balance, holdings.reconciled) == (250_000, True)
    assert {x.id_funding_request: x.capital for x in holdings.investments} == {
        1002: 60_000,
        1003: 100_000,
        1004: 100_000,
    }
