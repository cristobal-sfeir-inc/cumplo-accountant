import json
from base64 import b64encode
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
from cumplo_common.database import firestore
from cumplo_common.models import PublicEvent, User
from fastapi.testclient import TestClient

from cumplo_accountant import dependencies
from cumplo_accountant.main import app
from tests.conftest import USER, System
from tests.fake_cumplo import EMAIL, PASSWORD, payment
from tests.memory import MemoryOrderBook

HEADERS = {"X-API-KEY": "key"}
NOW = datetime(2027, 1, 4, 12, tzinfo=UTC)
UNLIMITED = {"enabled": True, "maximum_per_order": 100_000, "orders_left": None}
LOGIN = {"email": EMAIL, "password": PASSWORD}


@pytest.fixture
def user() -> User:
    return User.model_validate({"id": USER, "name": "Someone", "api_key": "key", "email": "a@example.com"})


@pytest.fixture
def queue() -> MagicMock:
    return MagicMock()


@pytest.fixture
def announcer() -> MagicMock:
    return MagicMock()


@pytest.fixture
def book() -> MemoryOrderBook:
    return MemoryOrderBook()


@pytest.fixture
def api(  # noqa: PLR0913, PLR0917
    system: System,
    user: User,
    queue: MagicMock,
    announcer: MagicMock,
    book: MemoryOrderBook,
    monkeypatch: pytest.MonkeyPatch,
) -> TestClient:
    users = MagicMock()
    users.get.return_value = user
    monkeypatch.setitem(firestore.client.__dict__, "users", users)
    overrides = {
        dependencies.get_source: lambda: system.source,
        dependencies.get_vault: lambda: system.vault,
        dependencies.get_ledger: lambda: system.ledger,
        dependencies.get_queue: lambda: queue,
        dependencies.get_synchronizer: lambda: system.sync,
        dependencies.get_announcer: lambda: announcer,
        dependencies.get_book: lambda: book,
    }
    monkeypatch.setattr(app, "dependency_overrides", overrides)
    return TestClient(app)


def event(content: dict[str, object] | None = None) -> dict[str, object]:
    data = b64encode(json.dumps(content or {}).encode()).decode()
    return {"message": {"messageId": "1", "data": data, "attributes": {"id_user": USER}}, "subscription": "x"}


PATHS = ["/portfolio", "/balance", "/portfolio/owed", "/portfolio/cashflow", "/portfolio/exposure", "/investments"]
PATHS += ["/investments/1", "/movements", "/analytics/profit", "/analytics/profit/monthly", "/analytics/return"]


def test_from_connection_to_portfolio(api: TestClient, system: System, queue: MagicMock) -> None:
    """Should connect, read and answer everything."""
    system.cumplo.add(1)
    system.cumplo.add(2, "PAGADA")
    assert api.get("/portfolio", headers=HEADERS).status_code == 404
    assert api.put("/credentials", json=LOGIN, headers=HEADERS).status_code == 202
    queue.add.assert_called_once_with(USER)
    assert "Try again" in api.get("/portfolio", headers=HEADERS).json()["detail"]
    assert api.post("/sync", json=event()).status_code == 204

    for path in PATHS:
        answer = api.get(path, headers=HEADERS)
        assert answer.status_code == 200
        assert {"as_of", "stale", "stale_reason", "reconciled"} <= answer.json().keys()
    portfolio = api.get("/portfolio", headers=HEADERS).json()
    assert (portfolio["balance"], portfolio["invested"], portfolio["owed"]["capital"]) == (250_000, 100_000, 100_000)
    assert [x["id"] for x in api.get("/investments?status=PAID", headers=HEADERS).json()["investments"]] == [2]


@pytest.mark.parametrize("path", PATHS)
def test_needs_a_key(api: TestClient, path: str) -> None:
    """Should answer nothing without a key."""
    assert api.get(path).status_code == 401


def test_profit(api: TestClient, system: System) -> None:
    """Should answer the same in every route, and accept dates."""
    system.cumplo.add(1, "PAGADA", payments=[payment(1, 100_000, 5_000, at="2026-12-10")])
    system.connect()
    system.sync.run(USER)
    expected = 5_000 - 500 - 95 - 500
    assert api.get("/analytics/profit", headers=HEADERS).json()["total"] == expected
    months = {x["month"]: x["total"] for x in api.get("/analytics/profit/monthly", headers=HEADERS).json()["months"]}
    assert (months["2026-11"], months["2026-12"]) == (-500, expected + 500)
    answer = api.get("/analytics/profit?from=2026-12-01&to=2026-12-31", headers=HEADERS).json()
    assert (answer["total"], answer["entry_fees"]) == (expected + 500, 0)
    assert api.get("/investments/1", headers=HEADERS).json()["profit"] == expected
    assert api.get("/analytics/profit?from=yesterday", headers=HEADERS).status_code == 422


def test_unknown_credit(api: TestClient, system: System) -> None:
    """Should not tell whether the credit exists for somebody else."""
    system.connect()
    system.sync.run(USER)
    assert api.get("/investments/99", headers=HEADERS).status_code == 404
    assert api.post("/investments/99/loss", headers=HEADERS).status_code == 404


def test_loss(api: TestClient, system: System) -> None:
    """Should mark, keep the first amount and undo it."""
    system.cumplo.add(1)
    system.cumplo.add(2, "PAGADA")
    system.connect()
    system.sync.run(USER)
    assert api.post("/investments/2/loss", headers=HEADERS).status_code == 409
    first = api.post("/investments/1/loss", headers=HEADERS).json()
    assert first["amount"] == 100_000
    assert api.post("/investments/1/loss", headers=HEADERS).json() == first
    assert api.get("/portfolio/owed", headers=HEADERS).json()["capital_marked_as_lost"] == 100_000
    system.sync.run(USER)
    assert api.get("/investments/1", headers=HEADERS).json()["marked_as_lost"]
    assert api.delete("/investments/1/loss", headers=HEADERS).status_code == 204
    assert api.get("/portfolio/owed", headers=HEADERS).json()["capital"] == 100_000


def test_refresh_only_once(api: TestClient, system: System, queue: MagicMock) -> None:
    """Should request a single reading, however many times it's asked."""
    assert api.post("/portfolio/refresh", headers=HEADERS).status_code == 404
    system.connect()
    statuses = [api.post("/portfolio/refresh", headers=HEADERS).status_code for _ in range(11)]
    assert statuses == [202] + [200] * 10
    queue.add.assert_called_once()


def test_wrong_login(api: TestClient, system: System, queue: MagicMock) -> None:
    """Should explain the problem without saving or repeating the password."""
    answer = api.put("/credentials", json=LOGIN | {"password": "wrong-one"}, headers=HEADERS)
    assert (answer.status_code, answer.json()["detail"]) == (400, "Cumplo rejected the email or password")
    answer = api.put("/credentials", json={"password": ["secret-value"]}, headers=HEADERS)
    assert answer.status_code == 422
    assert "secret-value" not in answer.text
    assert not system.vault.connections
    queue.add.assert_not_called()


def test_old_reading_is_stale(api: TestClient, system: System) -> None:
    """Should keep answering, and say that it's old."""
    system.connect()
    system.sync.run(USER)
    system.ledger.update_state(USER, as_of=system.clock().replace(year=2020))
    answer = api.get("/portfolio", headers=HEADERS).json()
    assert (answer["stale"], answer["balance"]) == (True, 250_000)


def test_delete(api: TestClient, system: System) -> None:
    """Should remove the login, and the portfolio if asked."""
    system.connect()
    assert api.delete("/credentials", headers=HEADERS).status_code == 204
    assert not system.vault.connections
    assert system.ledger.states
    assert api.delete("/credentials?delete_portfolio=true", headers=HEADERS).status_code == 204
    assert not system.ledger.states


def test_request_all(api: TestClient, system: System, user: User, queue: MagicMock) -> None:
    """Should request one reading for each account, only when the system asks."""
    system.connect()
    assert api.post("/sync/all", json=event()).status_code == 403
    user.is_admin = True
    assert api.post("/sync/all", json=event()).status_code == 204
    queue.add.assert_called_once_with(USER)


def test_alerts_that_cannot_be_announced(api: TestClient, system: System, announcer: MagicMock) -> None:
    """Should finish the reading, and announce them in the next one."""
    system.cumplo.add(1)
    system.connect()
    api.post("/sync", json=event())
    announcer.announce.reset_mock()  # NOTE: The real date may be one of those with a summary
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    system.clock.now = datetime.now(UTC)
    system.cumplo.add(1, payments=[payment(1, 20_000, 1_000, at=today)])
    announcer.announce.side_effect = RuntimeError("Down")
    assert api.post("/sync", json=event()).status_code == 204
    announcer.announce.side_effect = None
    announcer.announce.reset_mock()
    assert api.post("/sync", json=event()).status_code == 204
    assert (USER, PublicEvent.PAYMENT_RECEIVED) in [x.args[:2] for x in announcer.announce.call_args_list]


def test_partial_reading_continues(api: TestClient, system: System, queue: MagicMock) -> None:
    """Should request another reading when there was no time to finish."""
    for id_ in range(1, 300):
        system.cumplo.add(id_, "PAGADA")
    system.connect()
    assert api.post("/sync", json=event()).status_code == 204
    queue.add.assert_called_once_with(USER)
    assert api.get("/portfolio", headers=HEADERS).json()["unread_credits"] > 0


def test_cannot_move_money() -> None:
    """Should not contain any way to move money, except for investing in a single place."""
    code = "\n".join(x.read_text() for x in Path("cumplo_accountant").rglob("*.py")).lower()
    assert code.count("httpmethod.post") == 3  # The login, the simulation and the investment
    assert code.count("_client.invest(") == code.count("_source.invest(") == 1
    assert not [x for x in ("withdraw", "/reserve", "transfers", "bank-accounts", "bank_account") if x in code]


def order() -> dict[str, object]:
    expiry = datetime.now(UTC) + timedelta(minutes=10)
    terms = {"entry_fee": 0, "irr": "20.5", "due_date": "2027-06-01", "installments": 1}
    return {"id": 7, "amount": 100_000, "expires_at": expiry.isoformat(), **terms}


def test_orders_are_off_by_default(api: TestClient, system: System, announcer: MagicMock) -> None:
    """Should send nothing in an ordinary deployment, and say why."""
    system.cumplo.offer(7)
    system.connect()
    api.put("/portfolio/orders/permission", json=UNLIMITED, headers=HEADERS)
    assert api.post("/orders", json=event(order())).status_code == 204
    assert announcer.announce.call_args.args[2].reason == "Investing is switched off"
    assert not system.cumplo.orders


def test_order(
    api: TestClient,
    system: System,
    book: MemoryOrderBook,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Should go from the permission to an unclear order that a person closes."""
    monkeypatch.setattr(dependencies, "INVESTING_ENABLED", True)
    system.cumplo.offer(7)
    system.cumplo.after_investing = lambda _: httpx.Response(200)
    system.connect()
    assert api.get("/portfolio/orders", headers=HEADERS).json() == {
        "permission": {"enabled": False, "maximum_per_order": None, "orders_left": None},
        "orders": [],
    }
    permission = {"enabled": True, "maximum_per_order": 100_000, "orders_left": 1}
    assert api.put("/portfolio/orders/permission", json=permission, headers=HEADERS).json() == permission

    assert api.post("/orders", json=order(), headers=HEADERS).status_code == 403
    assert not system.cumplo.orders
    assert api.post("/orders", json=event(order())).status_code == 204
    assert len(system.cumplo.orders) == 1
    assert "needs attention" in caplog.text
    answer = api.get("/portfolio/orders", headers=HEADERS).json()
    assert (answer["permission"]["orders_left"], answer["orders"][0]["status"]) == (0, "unknown")

    path = "/portfolio/orders/7/close"
    assert api.post(path, json={"invested": True}, headers=HEADERS).status_code == 409
    system.clock.advance(400)
    system.sync.run(USER)
    monkeypatch.setattr(book, "orders", {k: v.model_copy(update={"created_at": NOW}) for k, v in book.orders.items()})
    assert api.post(path, json={"invested": True}).status_code == 401
    assert api.post(path, json={"invested": True}, headers=HEADERS).json() == {"status": "confirmed"}
    assert api.post(path, json={"invested": True}, headers=HEADERS).status_code == 409


def test_order_while_reading(api: TestClient, system: System, monkeypatch: pytest.MonkeyPatch) -> None:
    """Should fail, so that it's delivered again."""
    monkeypatch.setattr(dependencies, "INVESTING_ENABLED", True)
    system.cumplo.offer(7)
    system.connect()
    api.put("/portfolio/orders/permission", json=UNLIMITED, headers=HEADERS)
    system.ledger.acquire(USER, datetime.now(UTC), timedelta(minutes=5))
    assert api.post("/orders", json=event(order())).status_code == 503
    assert not system.cumplo.orders


@pytest.mark.parametrize(
    "change", [{"maximum_per_order": 0}, {"orders_left": -1}, {"enabled": "maybe"}, {"order_left": 1}]
)
def test_wrong_permission(api: TestClient, change: dict) -> None:
    """Should refuse it and keep nothing, even if something is only missing."""
    permission: dict = {"enabled": True, "maximum_per_order": 100_000, "orders_left": 1}
    assert api.put("/portfolio/orders/permission", json=permission | change, headers=HEADERS).status_code == 422
    del permission["orders_left"]
    assert api.put("/portfolio/orders/permission", json=permission, headers=HEADERS).status_code == 422
    assert not api.get("/portfolio/orders", headers=HEADERS).json()["permission"]["enabled"]
