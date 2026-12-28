from datetime import timedelta

import httpx
import pytest

from cumplo_accountant.business.connection import AccountConflictError, connect, disconnect
from cumplo_accountant.business.sync import RESERVATION, Outcome
from cumplo_accountant.models import CreditStatus
from cumplo_accountant.ports import LoginRejectedError, SourceError
from tests.conftest import USER, System
from tests.fake_cumplo import EMAIL, PASSWORD, Failure, installment, payment

DAY = 24 * 60 * 60


def fail(status: int) -> Failure:
    return lambda _: httpx.Response(status, text="<html>")


def disconnect_network(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("Name or service not known", request=request)


def test_first_reading(system: System) -> None:
    """Should read everything, including two investments in the same opportunity."""
    system.cumplo.add(1, "PAGADA", payments=[payment(1, 100_000, 5_000)])
    system.cumplo.add(2, operation=500)
    system.cumplo.add(3, "MORA", operation=500)
    system.connect()

    assert system.sync.run(USER) is Outcome.COMPLETE
    assert set(system.ledger.credits) == {1, 2, 3}
    assert all(x.detail for x in system.ledger.credits.values())
    state = system.ledger.states[USER]
    assert (state.reconciled, state.unread_credits, state.error) == (True, 0, None)
    assert state.snapshot
    assert (state.snapshot.balance, state.snapshot.other_currencies) == (250_000, {"USD": 12.5})


def test_more_than_a_page(system: System) -> None:
    """Should read every page."""
    for id_ in range(1, 251):
        system.cumplo.add(id_, "PAGADA", payments=[payment(id_, 100_000, 5_000)])
    system.connect()
    while system.sync.run(USER) is Outcome.PARTIAL:
        pass
    assert len(system.ledger.credits) == 250
    assert system.cumplo.requests["detail"] == 250


def test_totals_come_first(system: System) -> None:
    """Should show the totals of a new account while its history is being read."""
    system.cumplo.add(1)
    system.connect()
    seen = []
    system.cumplo.failures["detail"] = lambda _: seen.append(system.ledger.states[USER])
    system.sync.run(USER)
    assert seen[0].snapshot
    assert seen[0].unread_credits == 1


def test_detail_without_its_entry_fee(system: System) -> None:
    """Should read again what was saved before the fee was known."""
    system.cumplo.add(1, "PAGADA", payments=[payment(1, 100_000, 5_000)])
    system.connect()
    system.sync.run(USER)
    detail = system.ledger.credits[1].detail
    assert detail
    detail.entry_fee = None
    system.sync.run(USER)
    assert system.ledger.credits[1].entry_fee == 500
    system.cumplo.requests.clear()
    system.sync.run(USER)
    assert system.cumplo.requests["detail"] == 0


def test_nothing_changed(system: System) -> None:
    """Should only read open credits, and write nothing."""
    system.cumplo.add(1, "PAGADA", payments=[payment(1, 100_000, 5_000)])
    system.cumplo.add(2)
    system.connect()
    system.sync.run(USER)
    system.cumplo.requests.clear()
    system.ledger.written.clear()

    assert system.sync.run(USER) is Outcome.COMPLETE
    assert system.cumplo.requests["detail"] == 1
    assert system.ledger.written == []


def test_interrupted_first_reading(system: System) -> None:
    """Should continue where it stopped, every time."""
    for id_ in range(1, 31):
        system.cumplo.add(id_, "PAGADA", payments=[payment(id_, 100_000, 5_000)])
    system.connect()

    for stop in (5, 11, 17):

        def crash(_: httpx.Request, stop: int = stop) -> None:
            if system.cumplo.requests["detail"] > stop:
                raise KeyboardInterrupt

        system.cumplo.failures["detail"] = crash
        with pytest.raises(KeyboardInterrupt):
            system.sync.run(USER)

    system.cumplo.failures.clear()
    assert system.sync.run(USER) is Outcome.COMPLETE
    assert all(x.detail for x in system.ledger.credits.values())
    assert system.cumplo.requests["detail"] == 30 + 3


def test_abandoned_reservation(system: System) -> None:
    """Should let another worker continue when the previous one died."""
    system.connect()
    assert system.ledger.acquire(USER, system.clock(), RESERVATION)
    assert system.sync.run(USER) is Outcome.BUSY
    system.clock.advance(RESERVATION.total_seconds())
    assert system.sync.run(USER) is Outcome.COMPLETE


def test_expired_session(system: System) -> None:
    """Should log in once and finish without repeating anything."""
    for id_ in range(1, 6):
        system.cumplo.add(id_)
    system.connect()

    def expire(_: httpx.Request) -> None:
        if system.cumplo.requests["detail"] == 3:
            system.cumplo.expire_sessions()

    system.cumplo.failures["detail"] = expire
    assert system.sync.run(USER) is Outcome.COMPLETE
    assert system.cumplo.requests["login"] == 1
    assert len(system.ledger.credits) == 5

    system.sync.run(USER)
    assert system.cumplo.requests["login"] == 1


def test_session_that_never_works(system: System) -> None:
    """Should not log in over and over."""
    system.connect()
    system.cumplo.failures["credits"] = fail(401)
    assert system.sync.run(USER) is Outcome.FAILED
    assert system.cumplo.requests["login"] == 1
    assert system.vault.connections[USER].valid


def test_password_changed_at_cumplo(system: System) -> None:
    """Should stop trying until the person sends the new one."""
    system.cumplo.add(1)
    system.connect()
    system.sync.run(USER)
    system.cumplo.password = "another"
    system.cumplo.expire_sessions()

    assert [system.sync.run(USER) for _ in range(3)] == [Outcome.FAILED, Outcome.NOT_CONNECTED, Outcome.NOT_CONNECTED]
    assert system.cumplo.requests["login"] == 1
    assert system.ledger.states[USER].error == LoginRejectedError.reason
    assert set(system.ledger.credits) == {1}

    connect(system.source, system.vault, system.ledger, USER, EMAIL, "another")
    assert system.sync.run(USER) is Outcome.COMPLETE
    assert system.ledger.states[USER].error is None


@pytest.mark.parametrize("failure", [fail(x) for x in (400, 403, 404, 429, 500, 503)] + [disconnect_network])
def test_login_problem_keeps_the_password(system: System, failure: Failure) -> None:
    """Should log in once and never blame the password."""
    system.connect()
    system.cumplo.expire_sessions()
    system.cumplo.failures["login"] = failure
    assert system.sync.run(USER) is Outcome.FAILED
    assert system.cumplo.requests["login"] == 1
    assert system.vault.connections[USER].valid

    system.cumplo.failures.clear()
    assert system.sync.run(USER) is Outcome.COMPLETE


@pytest.mark.parametrize("name", ["credits", "summary", "balances", "movements", "detail"])
@pytest.mark.parametrize(
    "answer", [fail(500), fail(403), fail(200), lambda _: httpx.Response(200, json={}), disconnect_network]
)
def test_failed_reading_keeps_what_was_known(system: System, name: str, answer: Failure) -> None:
    """Should not lose or alter anything, and say what happened."""
    system.cumplo.add(1)
    system.connect()
    system.sync.run(USER)
    before, as_of = system.ledger.get_credits(USER), system.ledger.states[USER].as_of
    system.clock.advance(3600)
    system.cumplo.failures[name] = answer

    outcome = system.sync.run(USER)
    state = system.ledger.states[USER]
    ignored = {"unreadable"}
    assert [x.json(exclude=ignored) for x in system.ledger.get_credits(USER)] == [
        x.json(exclude=ignored) for x in before
    ]
    if outcome is Outcome.FAILED:
        assert state.error
        assert state.as_of == as_of
    else:
        assert (name, state.unread_credits) == ("detail", 1)

    system.cumplo.failures.clear()
    assert system.sync.run(USER) is Outcome.COMPLETE
    assert (system.ledger.states[USER].error, system.ledger.states[USER].unread_credits) == (None, 0)


def test_incomplete_list(system: System) -> None:
    """Should not trust a list that is empty, short or has an unknown status."""
    for id_ in (1, 2):
        system.cumplo.add(id_)
    system.connect()
    system.sync.run(USER)
    kept = dict(system.cumplo.credits)

    system.cumplo.credits.clear()
    assert system.sync.run(USER) is Outcome.FAILED
    system.cumplo.credits = {1: kept[1]}
    assert system.sync.run(USER) is Outcome.FAILED
    system.cumplo.credits, system.cumplo.announced = dict(kept), 3
    assert system.sync.run(USER) is Outcome.FAILED
    system.cumplo.credits[2], system.cumplo.announced = kept[2] | {"estado": "NUEVO"}, None
    assert system.sync.run(USER) is Outcome.FAILED
    assert set(system.ledger.credits) == {1, 2}


def test_detail_of_another_credit(system: System) -> None:
    """Should not mix credits."""
    system.cumplo.add(1)
    system.cumplo.details[1]["oportunidad"]["id_operacion"] = 5
    system.connect()
    system.sync.run(USER)
    assert not system.ledger.credits[1].detail


def test_new_person(system: System) -> None:
    """Should work without any credit."""
    system.connect()
    assert system.sync.run(USER) is Outcome.COMPLETE
    assert system.ledger.states[USER].reconciled


def test_credit_ends(system: System) -> None:
    """Should read the last payment, even if it arrives some days after the credit ended."""
    system.cumplo.add(1)
    system.connect()
    system.sync.run(USER)
    system.cumplo.add(1, "PAGADA")
    system.sync.run(USER)
    assert system.ledger.credits[1].status is CreditStatus.PAID
    assert system.ledger.credits[1].owed == 0

    system.clock.advance(2 * DAY)
    system.cumplo.add(1, "PAGADA", payments=[payment(9, 100_000, 5_000)])
    system.sync.run(USER)
    detail = system.ledger.credits[1].detail
    assert detail
    assert [x.id for x in detail.payments] == [9]

    system.cumplo.requests.clear()
    system.sync.run(USER)
    assert system.cumplo.requests["detail"] == 0


def test_ended_credit_that_cannot_be_read(system: System) -> None:
    """Should stop counting it as owed, and insist until it's read."""
    system.cumplo.add(1)
    system.connect()
    system.sync.run(USER)
    system.cumplo.add(1, "PAGADA", payments=[payment(9, 100_000, 5_000)])
    system.cumplo.failures["detail"] = fail(200)
    system.sync.run(USER)
    assert system.ledger.credits[1].owed == 0

    system.cumplo.failures.clear()
    system.clock.advance(30 * DAY)
    system.sync.run(USER)
    assert system.ledger.credits[1].detail
    assert system.ledger.credits[1].detail.payments
    assert not system.ledger.credits[1].outdated


def test_a_few_unreadable_credits(system: System) -> None:
    """Should read the rest, and leave those for the end the next time."""
    for id_ in range(1, 11):
        system.cumplo.add(id_, "PAGADA", payments=[payment(id_, 100_000, 5_000)])
    for id_ in (8, 9, 10):
        system.cumplo.details[id_]["pagos"] = None
    system.connect()
    assert system.sync.run(USER) is Outcome.COMPLETE
    assert system.ledger.states[USER].unread_credits == 3
    assert len([x for x in system.ledger.credits.values() if x.detail]) == 7

    system.cumplo.requests.clear()
    system.sync.run(USER)
    assert system.cumplo.requests["detail"] == 3


def test_format_that_changed(system: System) -> None:
    """Should give up soon, instead of asking for every credit over and over."""
    for id_ in range(1, 300):
        system.cumplo.add(id_, "PAGADA")
        system.cumplo.details[id_] = {}
    system.connect()
    assert system.sync.run(USER) is Outcome.FAILED
    assert system.cumplo.requests["detail"] == 5
    assert system.ledger.states[USER].error


def test_totals_that_do_not_match(system: System) -> None:
    """Should say that the credits don't add up to what Cumplo reports."""
    system.cumplo.add(1)
    system.connect()
    answer = {k: {"raw": 1} for k in ("saldoCumplo", "inversiones", "tokens", "pendienteTransferencia", "total")}
    system.cumplo.failures["summary"] = lambda _: httpx.Response(200, json={"summary": answer})
    assert system.sync.run(USER) is Outcome.COMPLETE
    assert not system.ledger.states[USER].reconciled


def test_movements(system: System) -> None:
    """Should add up the new ones, hide the RUT and keep those that Cumplo no longer shows."""

    def movement(id_: int, amount: int, description: str) -> dict[str, object]:
        parts = {"payment": max(amount, 0), "charge": min(amount, 0)}
        return {"id": id_, "date": "02/11/2026", "time": "10:30", "description": description, **parts}

    system.cumplo.movements = [movement(x, 10, f"Dispersión del Pago Operación #{x}000") for x in range(200, 0, -1)]
    system.connect()
    system.sync.run(USER)
    assert len(system.ledger.movements) == 200
    assert system.ledger.movements[7].id_operation == 7000

    system.cumplo.movements = [movement(201, -500, "Solicitud retiro inversionista: 11111111K")]
    system.sync.run(USER)
    assert len(system.ledger.movements) == 201
    assert system.ledger.movements[201].amount == -500
    assert "1111" not in system.ledger.movements[201].description


def test_nothing_is_shared_between_people(system: System) -> None:
    """Should send only the session of the account being read."""
    first = system.source.login(EMAIL, PASSWORD)
    second = system.source.login(EMAIL, PASSWORD)
    system.source.get_participants(first)
    system.source.get_participants(second)
    assert system.cumplo.cookies_received == ["", "", f"bff_session={first}", f"bff_session={second}"]


def test_connection_problems(system: System) -> None:
    """Should save nothing when the login fails or it isn't clear whose portfolio it is."""
    with pytest.raises(LoginRejectedError):
        connect(system.source, system.vault, system.ledger, USER, EMAIL, "wrong")
    system.cumplo.failures["login"] = fail(500)
    with pytest.raises(SourceError):
        connect(system.source, system.vault, system.ledger, USER, EMAIL, PASSWORD)
    system.cumplo.failures.clear()
    system.cumplo.participants = [(1, "1-9"), (2, "2-7")]
    with pytest.raises(AccountConflictError):
        connect(system.source, system.vault, system.ledger, USER, EMAIL, PASSWORD)
    assert not system.vault.connections
    assert not system.ledger.states

    connect(system.source, system.vault, system.ledger, USER, EMAIL, PASSWORD, rut="2-7")
    assert system.vault.connections[USER].participant.id == 2
    with pytest.raises(AccountConflictError):
        connect(system.source, system.vault, system.ledger, USER, EMAIL, PASSWORD, rut="1-9")
    assert system.vault.connections[USER].participant.id == 2


def test_disconnect(system: System) -> None:
    """Should remove the login, and the portfolio only if asked and nobody is updating it."""
    system.cumplo.add(1)
    system.connect()
    system.sync.run(USER)
    assert disconnect(system.vault, system.ledger, USER, system.clock(), forget=False)
    assert not system.vault.connections
    assert system.ledger.credits
    assert system.sync.run(USER) is Outcome.NOT_CONNECTED

    system.ledger.acquire(USER, system.clock(), timedelta(minutes=1))
    assert not disconnect(system.vault, system.ledger, USER, system.clock(), forget=True)
    system.clock.advance(60)
    assert disconnect(system.vault, system.ledger, USER, system.clock(), forget=True)
    assert not system.ledger.credits
    assert not system.ledger.states


def test_disconnected_during_a_reading(system: System) -> None:
    """Should not bring back a login that was just removed."""
    system.connect()

    def remove(_: httpx.Request) -> None:
        system.vault.delete(USER)
        system.cumplo.expire_sessions()

    system.cumplo.failures["credits"] = remove
    assert system.sync.run(USER) is Outcome.NOT_CONNECTED
    assert not system.vault.connections


def test_no_secrets_in_the_logs(system: System, caplog: pytest.LogCaptureFixture) -> None:
    """Should not write personal data, whatever fails."""
    caplog.set_level("DEBUG")
    system.cumplo.add(1, installments=[installment(1, "wrong", 1, 1)])
    system.connect()
    for name in ("credits", "detail", "login", "summary"):
        for failure in (fail(500), fail(200), fail(401), disconnect_network):
            system.cumplo.failures = {name: failure}
            system.sync.run(USER)
    connection = system.vault.connections[USER]
    text = caplog.text + repr(connection)
    assert text.count("Reading of") > 5
    assert not [x for x in (EMAIL, PASSWORD, "session-", "bff_session", "/1-9", "Borrower") if x in text]
