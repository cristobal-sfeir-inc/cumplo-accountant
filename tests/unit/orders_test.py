from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from cumplo_common.models import InvestmentRequest, InvestmentStatus, PrivateEvent, PublicEvent

from cumplo_accountant.business.orders import BusyError, NotClosableError, OrderService
from cumplo_accountant.business.permission import find_objection
from cumplo_accountant.business.sync import Session
from cumplo_accountant.integrations.cumplo import answers
from cumplo_accountant.models import Order, OrderStatus, Permission
from cumplo_accountant.ports import SessionExpiredError
from tests.conftest import USER, System
from tests.memory import MemoryOrderBook

ID = 1058199
A = 500_000


class Desk:
    """The service that sends orders, with everything around it."""

    def __init__(self, system: System) -> None:
        self.system, self.cumplo, self.book, self.queue = system, system.cumplo, MemoryOrderBook(), MagicMock()
        self.results: list[Any] = []
        self.service = self.build()
        self.cumplo.balance = 10_000_000
        self.cumplo.offer(ID)
        self.cumplo.add(1)
        system.connect()
        self.book.permission = Permission(enabled=True, maximum_per_order=A)

    def build(self, *, enabled: bool = True) -> OrderService:
        system = self.system
        return OrderService(
            system.source, system.vault, system.ledger, self.book, self, self.queue, system.clock, enabled=enabled
        )

    def announce(self, id_user: str, event: PrivateEvent | PublicEvent, content: Any) -> None:
        assert (id_user, event) == (USER, PrivateEvent.INVESTMENT_SETTLED)
        self.results.append(event.model.model_validate(content.json()))

    def request(self, id_: int = ID, amount: int = A, **changes: Any) -> InvestmentRequest:
        values = {"entry_fee": 0, "irr": Decimal("20.5"), "due_date": "2027-06-01T00:00:00.000Z", "installments": 1}
        expiry = self.system.clock() + timedelta(minutes=10)
        return InvestmentRequest.model_validate({
            "id": id_,
            "amount": amount,
            "expires_at": expiry,
            **values,
            **changes,
        })

    def execute(self, **changes: Any) -> InvestmentStatus:
        self.service.execute(USER, self.request(**changes))
        return self.results[-1].status

    def read(self) -> None:
        self.system.sync.run(USER)
        self.service.reconcile(USER)


@pytest.fixture
def desk(system: System, monkeypatch: pytest.MonkeyPatch) -> Desk:
    monkeypatch.setattr(answers, "REJECTED", [lambda x: x.status_code == 422])
    return Desk(system)


def answer(status: int, **options: Any) -> Callable[[httpx.Request], httpx.Response]:
    return lambda _: httpx.Response(status, **options)


def fail(error: type[Exception]) -> Callable[[httpx.Request], httpx.Response]:
    def raise_(_: httpx.Request) -> httpx.Response:
        raise error("Broken")

    return raise_


def test_from_start_to_finish(desk: Desk) -> None:
    """Should send one request, and confirm it with the next reading."""
    desk.read()
    assert desk.execute() is InvestmentStatus.ACCEPTED
    [order] = desk.cumplo.orders
    assert (order["operacion"], order["monto"]) == (str(ID), A)
    desk.queue.add.assert_called_once_with(USER)
    desk.read()
    assert desk.results[-1].status is InvestmentStatus.CONFIRMED
    assert desk.book.orders[ID].status is OrderStatus.CONFIRMED
    assert len(desk.cumplo.orders) == 1


@pytest.mark.parametrize(
    "permission",
    [
        Permission(),
        Permission(maximum_per_order=A),
        Permission(enabled=True),
        Permission(enabled=True, maximum_per_order=A - 1),
        Permission(enabled=True, maximum_per_order=A, orders_left=0),
    ],
)
def test_without_permission(desk: Desk, permission: Permission) -> None:
    """Should send nothing unless everything is allowed."""
    desk.book.permission = permission
    assert desk.execute() is InvestmentStatus.BLOCKED
    assert not desk.cumplo.orders


def test_switched_off(desk: Desk) -> None:
    """Should send nothing, whatever the person allows, and not even ask Cumplo."""
    desk.service = desk.build(enabled=False)
    assert desk.execute() is InvestmentStatus.BLOCKED
    assert not desk.cumplo.requests


@pytest.mark.parametrize(
    "changes",
    [
        {"monto": A + 1},
        {"status": "RECHAZADA"},
        {"motivo_rechazo": "Something"},
        {"operacion": {"data": {"id": ID + 1}}},
        {"operacion": None},
    ],
)
def test_answer_about_something_else(desk: Desk, changes: dict[str, Any]) -> None:
    """Should not trust an answer that isn't exactly about what was ordered."""
    made = {"monto": A, "status": "RECAUDACION", "motivo_rechazo": None, "operacion": {"data": {"id": ID}}}
    body = {"data": {"id": 5, "attributes": made | changes}}
    desk.cumplo.after_investing = lambda _: httpx.Response(200, json=body)
    assert desk.execute() is InvestmentStatus.UNKNOWN


def test_refusals_are_unclear_until_a_real_one(system: System) -> None:
    """Should stop everything, without the refusal that the other tests invent."""
    system.cumplo.failures["invest"] = answer(422)
    assert Desk(system).execute() is InvestmentStatus.UNKNOWN


def test_next_order_while_the_first_gathers_investors(desk: Desk) -> None:
    """Should keep the totals right, or automatic investing would stop after each order."""
    assert desk.execute() is InvestmentStatus.ACCEPTED
    desk.read()
    state = desk.system.ledger.get_state(USER)
    assert state is not None
    assert state.reconciled
    desk.cumplo.offer(2)
    assert desk.execute(id_=2) is InvestmentStatus.ACCEPTED


def test_repeated_event(desk: Desk) -> None:
    """Should answer the same without sending it again, even if the first answer never arrived."""
    for _ in range(10):
        assert desk.execute() is InvestmentStatus.ACCEPTED
    assert len(desk.cumplo.orders) == 1


@pytest.mark.parametrize("error", [httpx.ReadTimeout, httpx.RemoteProtocolError, httpx.ReadError, ValueError])
def test_lost_answer(desk: Desk, error: type[Exception]) -> None:
    """Should stop everything when Cumplo invested and the answer was lost, until the investment appears."""
    desk.cumplo.after_investing = fail(error)
    desk.cumplo.hides_new_credits = True
    desk.read()
    assert desk.execute() is InvestmentStatus.UNKNOWN
    assert desk.execute() is InvestmentStatus.UNKNOWN

    desk.cumplo.offer(2)
    assert desk.execute(id_=2) is InvestmentStatus.BLOCKED
    assert desk.results[-1].reason == "Another order is unresolved"
    desk.read()
    assert desk.book.orders[ID].status is OrderStatus.UNKNOWN

    desk.cumplo.hides_new_credits = False
    desk.read()
    assert desk.book.orders[ID].status is OrderStatus.CONFIRMED
    assert len(desk.cumplo.orders) == 1


@pytest.mark.parametrize(
    "failure",
    [
        answer(200, json={}),
        answer(200, text="<html>"),
        answer(204),
        answer(302, headers={"location": "https://cumplo.test/inversionistas/investments/CL"}),
        *(answer(x) for x in (400, 401, 403, 404, 409, 429, 500, 502, 503)),
        fail(httpx.ConnectTimeout),
        fail(httpx.ConnectError),
    ],
)
def test_unclear_answers(desk: Desk, failure: Callable[[httpx.Request], httpx.Response]) -> None:
    """Should make one request, log in no more, and never try again."""
    desk.read()
    logins = desk.cumplo.logins
    desk.cumplo.failures["invest"] = failure
    for _ in range(3):
        assert desk.execute() is InvestmentStatus.UNKNOWN
        desk.read()
    assert len(desk.cumplo.orders) == 1
    assert desk.cumplo.logins == logins


def test_rejected(desk: Desk) -> None:
    """Should allow other orders, but never the same one."""
    desk.cumplo.failures["invest"] = answer(422)
    assert desk.execute() is InvestmentStatus.REJECTED
    del desk.cumplo.failures["invest"]
    assert desk.execute() is InvestmentStatus.REJECTED
    desk.cumplo.offer(2)
    assert desk.execute(id_=2) is InvestmentStatus.ACCEPTED
    assert [x["operacion"] for x in desk.cumplo.orders] == [str(ID), "2"]


@pytest.mark.parametrize(
    ("offer", "order", "reason"),
    [
        ({"max_inversion": A - 1}, {}, "There isn't enough left in the opportunity"),
        ({"max_inversion": A + 99_999}, {}, "There isn't enough left in the opportunity"),
        ({"max_inversion": A + 100_000}, {}, None),
        ({"max_inversion": A}, {}, None),
        ({"tir": 20.4}, {}, "The return is lower"),
        ({"tir": 20.6}, {}, None),
        ({"cuotas": 2}, {}, "The schedule changed"),
        ({"cuotas": 4}, {"installments": 4}, None),
        ({"fecha_vencimiento": "2027-06-02T00:00:00.000Z"}, {}, "The schedule changed"),
        ({"moneda": "USD"}, {}, "It isn't in Chilean pesos"),
        ({}, {"amount": 99_999}, "The amount is under the minimum"),
        ({}, {"amount": 100_000}, None),
    ],
)
def test_change_before_sending(desk: Desk, offer: dict, order: dict, reason: str | None) -> None:
    """Should send only what is still possible, with the same or better terms."""
    desk.cumplo.offer(ID, **offer)
    assert desk.execute(**order) is (InvestmentStatus.BLOCKED if reason else InvestmentStatus.ACCEPTED)
    assert desk.results[-1].reason == reason
    assert len(desk.cumplo.orders) == (0 if reason else 1)


def test_closed_opportunity(desk: Desk) -> None:
    """Should send nothing, and be able to try again if it opens."""
    offered = desk.cumplo.opportunities.pop(ID)
    assert desk.execute() is InvestmentStatus.BLOCKED
    assert not desk.book.orders
    desk.cumplo.opportunities[ID] = offered
    assert desk.execute() is InvestmentStatus.ACCEPTED


@pytest.mark.parametrize(("balance", "fee", "allowed"), [(A, 0, True), (A - 1, 0, False), (A, 1, False)])
def test_balance(desk: Desk, balance: int, fee: int, *, allowed: bool) -> None:
    """Should count the entry fee, with the balance of this moment."""
    desk.cumplo.balance = balance
    assert (desk.execute(entry_fee=fee) is InvestmentStatus.ACCEPTED) is allowed
    assert len(desk.cumplo.orders) == int(allowed)


@pytest.mark.parametrize("status", ["ACTIVADA", "RECAUDACION", "RECHAZADA"])
def test_already_invested_by_hand(desk: Desk, status: str) -> None:
    """Should notice an investment made after the latest reading."""
    desk.read()
    desk.cumplo.add(2, status, operation=ID)
    assert desk.execute() is InvestmentStatus.BLOCKED
    assert desk.results[-1].reason == "It's already invested"


@pytest.mark.parametrize("route", ["opportunity", "credits", "summary", "balances"])
@pytest.mark.parametrize("failure", [answer(403), answer(500), answer(200, json={}), fail(httpx.ReadTimeout)])
def test_failed_check(desk: Desk, route: str, failure: Callable[[httpx.Request], httpx.Response]) -> None:
    """Should send nothing if something can't be checked."""
    desk.cumplo.failures[route] = failure
    assert desk.execute() is InvestmentStatus.BLOCKED
    assert not desk.cumplo.orders


def test_expired(desk: Desk) -> None:
    """Should not send an old order, even if it expires while checking."""
    request = desk.request()
    desk.system.clock.advance(600)
    desk.service.execute(USER, request)
    assert (desk.results[-1].status, desk.results[-1].reason) == (InvestmentStatus.BLOCKED, "It expired")
    assert not desk.cumplo.requests

    desk.cumplo.failures["credits"] = lambda _: desk.system.clock.advance(600)
    assert desk.execute() is InvestmentStatus.BLOCKED
    assert not desk.cumplo.orders


def test_expired_session(desk: Desk) -> None:
    """Should log in again to check, but not to send."""
    desk.cumplo.expire_sessions()
    logins = desk.cumplo.logins
    assert desk.execute() is InvestmentStatus.ACCEPTED
    assert desk.cumplo.logins == logins + 1

    def expire(_: httpx.Request) -> None:
        desk.cumplo.expire_sessions()

    desk.cumplo.offer(2)
    desk.cumplo.failures["invest"] = expire
    assert desk.execute(id_=2) is InvestmentStatus.UNKNOWN
    assert desk.cumplo.logins == logins + 1
    assert len(desk.cumplo.orders) == 2


def test_disconnected_account(desk: Desk) -> None:
    """Should send nothing with a password that was removed or no longer works."""
    desk.system.vault.mark_invalid(desk.system.vault.connections[USER])
    assert desk.execute() is InvestmentStatus.BLOCKED
    desk.system.vault.delete(USER)
    assert desk.execute() is InvestmentStatus.BLOCKED
    assert not desk.cumplo.orders


def test_busy_account(desk: Desk) -> None:
    """Should wait for a reading to end, and make readings wait."""
    ledger, now = desk.system.ledger, desk.system.clock()
    reservation = ledger.acquire(USER, now, timedelta(minutes=1))
    assert reservation
    with pytest.raises(BusyError):
        desk.execute()
    assert not desk.cumplo.orders
    ledger.release(USER, reservation)

    seen = []
    desk.cumplo.failures["invest"] = lambda _: seen.append(ledger.acquire(USER, now, timedelta(minutes=1)))
    assert desk.execute() is InvestmentStatus.ACCEPTED
    assert seen == [None]
    assert USER not in ledger.reservations


def test_one_order_left(desk: Desk) -> None:
    """Should switch itself off."""
    desk.book.permission = Permission(enabled=True, maximum_per_order=A, orders_left=1)
    desk.cumplo.offer(2)
    assert desk.execute() is InvestmentStatus.ACCEPTED
    assert desk.execute(id_=2) is InvestmentStatus.BLOCKED
    assert desk.results[-1].reason == "There are no orders left"
    assert len(desk.cumplo.orders) == 1


def test_balance_for_one(desk: Desk) -> None:
    """Should send only the first one."""
    desk.cumplo.balance = A + 1
    desk.cumplo.offer(2)
    assert desk.execute() is InvestmentStatus.ACCEPTED
    assert desk.execute(id_=2) is InvestmentStatus.BLOCKED


def test_balance_that_is_updated_late(desk: Desk) -> None:
    """Should not use the money of an accepted order again, until the investment appears."""
    desk.cumplo.balance = 2 * A
    desk.cumplo.hides_new_credits = True
    desk.cumplo.offer(2)
    desk.execute()
    desk.cumplo.balance = 2 * A - 1
    assert desk.execute(id_=2) is InvestmentStatus.BLOCKED
    assert desk.results[-1].reason == "The balance isn't enough"
    desk.cumplo.hides_new_credits = False
    desk.cumplo.balance = A
    assert desk.execute(id_=2) is InvestmentStatus.ACCEPTED


def test_two_orders_at_once(desk: Desk) -> None:
    """Should make the second one wait instead of blocking it."""
    desk.cumplo.offer(2)
    found = []

    def order_another(_: httpx.Request) -> None:
        with pytest.raises(BusyError):
            desk.service.execute(USER, desk.request(id_=2))
        found.append(len(desk.cumplo.orders))

    desk.cumplo.failures["invest"] = order_another
    assert desk.execute() is InvestmentStatus.ACCEPTED
    assert len(found) == 1
    del desk.cumplo.failures["invest"]
    assert desk.execute(id_=2) is InvestmentStatus.ACCEPTED


def test_late_investment(desk: Desk, caplog: pytest.LogCaptureFixture) -> None:
    """Should wait as long as needed, and warn after a day."""
    desk.cumplo.hides_new_credits = True
    desk.read()
    desk.execute()
    desk.system.clock.advance(30 * 60)
    desk.read()
    assert desk.book.orders[ID].status is OrderStatus.ACCEPTED
    assert "needs attention" not in caplog.text
    desk.system.clock.advance(24 * 60 * 60)
    desk.read()
    assert "needs attention" in caplog.text
    desk.cumplo.hides_new_credits = False
    desk.read()
    assert desk.book.orders[ID].status is OrderStatus.CONFIRMED


@pytest.mark.parametrize("amounts", [(A, A), (A - 1,)])
def test_investments_that_do_not_match(desk: Desk, amounts: tuple[int, ...]) -> None:
    """Should not confirm an unclear order with two investments, or with another amount."""
    desk.cumplo.failures["invest"] = answer(500)
    desk.execute()
    for index, amount in enumerate(amounts):
        desk.cumplo.add(50 + index, amount=amount, operation=ID)
    desk.read()
    assert desk.book.orders[ID].status is OrderStatus.UNKNOWN


@pytest.mark.parametrize("status", OrderStatus)
def test_an_order_is_written_once(desk: Desk, status: OrderStatus) -> None:
    """Should refuse the same one again, however it ended."""
    now = desk.system.clock()
    order = Order(id=ID, amount=A, status=status, created_at=now, updated_at=now)
    assert find_objection(desk.book.permission, [order], order) == "It was already sent"


def test_sending_never_logs_in(desk: Desk) -> None:
    """Should make a single attempt, even if it's told that the session ended."""
    session = Session(desk.system.source, desk.system.vault, desk.system.vault.connections[USER])
    session.read(lambda x: desk.system.source.get_opportunity(x, ID))
    attempt, logins = MagicMock(side_effect=SessionExpiredError), desk.cumplo.logins
    with pytest.raises(SessionExpiredError):
        session.send(attempt)
    attempt.assert_called_once()
    assert desk.cumplo.logins == logins


def test_refusals_are_final(desk: Desk) -> None:
    """Should say what isn't worth trying again."""
    desk.cumplo.offer(ID, tir=1)
    desk.execute()
    assert desk.results[-1].retryable
    desk.book.permission = Permission(enabled=True, maximum_per_order=A, orders_left=0)
    desk.execute()
    assert not desk.results[-1].retryable


def test_no_reading_while_cumplo_fails(desk: Desk) -> None:
    """Should not log in again and again."""
    desk.cumplo.failures["credits"] = answer(403)
    desk.execute()
    assert not desk.results[-1].retryable
    desk.queue.add.assert_not_called()


def test_closed_by_mistake(desk: Desk, caplog: pytest.LogCaptureFixture) -> None:
    """Should trust the account over the person, and warn once."""
    desk.cumplo.after_investing = answer(500)
    desk.cumplo.hides_new_credits = True
    desk.read()
    desk.execute()
    with pytest.raises(NotClosableError, match="recently"):
        desk.service.close(USER, ID, invested=False)
    desk.system.clock.advance(400)
    desk.read()
    desk.service.close(USER, ID, invested=False)
    assert desk.results[-1].status is InvestmentStatus.REJECTED
    with pytest.raises(NotClosableError):
        desk.service.close(USER, ID, invested=True)
    desk.cumplo.hides_new_credits = False
    caplog.clear()
    desk.read()
    desk.read()
    assert desk.results[-1].status is InvestmentStatus.CONFIRMED
    assert caplog.text.count("needs attention") == 1


def test_accepted_with_another_amount(desk: Desk) -> None:
    """Should let a person close it, because it never confirms by itself."""
    desk.cumplo.hides_new_credits = True
    desk.execute()
    desk.system.clock.advance(400)
    desk.read()
    assert desk.service.close(USER, ID, invested=True) is OrderStatus.CONFIRMED


def test_frozen_worker(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Should not send an order that was written long ago."""
    claim = desk.book.claim

    def freeze(id_user: str, order: Order) -> str | None:
        objection = claim(id_user, order)
        desk.system.clock.advance(11)
        return objection

    monkeypatch.setattr(desk.book, "claim", freeze)
    assert desk.execute() is InvestmentStatus.REJECTED
    assert not desk.cumplo.orders


def test_sent_while_waiting(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Should answer what happened with the original, not that it was blocked."""
    ledger, acquire = desk.system.ledger, desk.system.ledger.acquire

    def acquire_late(*args: Any) -> str | None:
        monkeypatch.setattr(ledger, "acquire", acquire)
        desk.execute()
        return acquire(*args)

    monkeypatch.setattr(ledger, "acquire", acquire_late)
    desk.execute()
    assert [x.status for x in desk.results] == [InvestmentStatus.ACCEPTED] * 2
    assert len(desk.cumplo.orders) == 1


class KilledError(BaseException):
    """What happens to a process that is stopped at once."""


@pytest.mark.parametrize("point", ["opportunity", "credits", "summary", "claim", "invest", "answer", "settle"])
def test_killed_at_any_moment(desk: Desk, monkeypatch: pytest.MonkeyPatch, point: str) -> None:
    """Should send one request at most, however many times the event arrives afterwards."""

    def die(*_: Any, **__: Any) -> Any:
        raise KilledError

    with monkeypatch.context() as patch:
        if point in {"claim", "settle"}:
            original = getattr(desk.book, point)

            def die_after(*args: Any, **options: Any) -> Any:
                if point == "claim":
                    original(*args, **options)
                raise KilledError

            patch.setattr(desk.book, point, die_after)
        elif point == "answer":
            patch.setattr(desk.cumplo, "after_investing", die)
        else:
            patch.setitem(desk.cumplo.failures, point, die)
        with pytest.raises(KilledError):
            desk.execute()

    desk.system.ledger.reservations.clear()
    was_written = ID in desk.book.orders
    if was_written:
        with pytest.raises(BusyError):
            desk.execute()
        desk.system.clock.advance(121)
    status = desk.execute()
    assert status is (InvestmentStatus.UNKNOWN if was_written else InvestmentStatus.ACCEPTED)
    for _ in range(3):
        desk.execute()
        desk.read()
    assert len(desk.cumplo.orders) <= 1


def test_no_personal_data_in_the_logs(desk: Desk, caplog: pytest.LogCaptureFixture) -> None:
    """Should never write the RUT, the password or the session."""
    caplog.set_level("DEBUG")
    desk.execute()
    desk.cumplo.offer(2)
    desk.cumplo.failures["invest"] = fail(httpx.ReadTimeout)
    desk.execute(id_=2)
    desk.read()
    text = caplog.text + "".join(str(x) for x in desk.results)
    for secret in ("1-9", "invented-password", "session-", "someone@example.com"):
        assert secret not in text
