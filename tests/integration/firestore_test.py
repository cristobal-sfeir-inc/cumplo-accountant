"""
Run against the Firestore emulator.

See `make integration`.

"""

import os
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest
import ulid
from cryptography.fernet import Fernet
from google.cloud.firestore import Client

from cumplo_accountant.business.connection import connect
from cumplo_accountant.business.sync import Outcome, Synchronizer
from cumplo_accountant.integrations.firestore import FirestoreLedger, FirestoreVault
from cumplo_accountant.models import Connection, Loss, Participant
from tests.conftest import USER, System
from tests.fake_cumplo import EMAIL, PASSWORD, payment

pytestmark = pytest.mark.skipif(not os.getenv("FIRESTORE_EMULATOR_HOST"), reason="Needs the Firestore emulator")

COPIES = 10
NOW = datetime(2027, 1, 4, tzinfo=UTC)


@pytest.fixture
def client() -> Generator[Client]:
    client = Client(project=f"test-{ulid.new()}".lower(), database="accounts")
    yield client
    client.close()


@pytest.fixture
def ledger(client: Client) -> FirestoreLedger:
    return FirestoreLedger(client)


@pytest.fixture
def vault(client: Client) -> FirestoreVault:
    return FirestoreVault(client, Fernet.generate_key().decode())


def test_whole_reading(system: System, client: Client, ledger: FirestoreLedger, vault: FirestoreVault) -> None:
    """Should keep the same as in memory, change nothing the second time and forget everything."""
    system.cumplo.add(1, "PAGADA", payments=[payment(1, 100_000.5, 5_000)])
    system.cumplo.add(2, "MORA")
    description = {"date": "02/11/2026", "time": "10:30", "description": "x", "payment": 1, "charge": 0}
    system.cumplo.movements = [{"id": 5, **description}]
    system.connect()
    system.sync.run(USER)

    connect(system.source, vault, ledger, USER, EMAIL, PASSWORD)
    sync = Synchronizer(system.source, vault, ledger, system.clock, system.clock.advance)
    assert sync.run(USER) is Outcome.COMPLETE
    credits_ = sorted(ledger.get_credits(USER), key=lambda x: x.id)
    assert [x.json() for x in credits_] == [system.ledger.credits[x].json() for x in (1, 2)]
    assert [x.id for x in ledger.get_movements(USER)] == [5]
    state = ledger.get_state(USER)
    assert state
    assert state.reconciled

    def get_times() -> list[object]:
        documents = client.collection("portfolios").document(USER).collection("credits").stream()
        return [x.update_time for x in documents]

    before = get_times()
    assert sync.run(USER) is Outcome.COMPLETE
    assert get_times() == before

    ledger.save_loss(USER, Loss(id_credit=2, amount=1, marked_at=NOW))
    assert set(ledger.get_losses(USER)) == {2}
    ledger.delete(USER)
    assert not ledger.get_state(USER)
    assert not ledger.get_credits(USER)
    assert not ledger.get_losses(USER)


def test_many_at_once(system: System, ledger: FirestoreLedger, vault: FirestoreVault) -> None:
    """Should log in and read once when many workers start together without a session."""
    system.cumplo.add(1)
    connect(system.source, vault, ledger, USER, EMAIL, PASSWORD)
    system.cumplo.expire_sessions()
    system.cumplo.requests.clear()
    sync = Synchronizer(system.source, vault, ledger, pause=lambda _: None)
    with ThreadPoolExecutor(COPIES) as executor:
        outcomes = list(executor.map(lambda _: sync.run(USER), range(COPIES)))
    assert set(outcomes) <= {Outcome.COMPLETE, Outcome.BUSY}
    assert system.cumplo.requests["login"] == 1

    with ThreadPoolExecutor(COPIES) as executor:
        requested = list(executor.map(lambda _: ledger.request(USER, NOW, timedelta(minutes=5)), range(COPIES)))
    assert sum(requested) == 1


def test_reservation(ledger: FirestoreLedger) -> None:
    """Should belong to one worker until it's released or it expires."""
    minute = timedelta(minutes=1)
    assert ledger.acquire(USER, NOW, minute) is None
    assert ledger.open(USER, 1)
    assert not ledger.open(USER, 2)
    first = ledger.acquire(USER, NOW, minute)
    assert first
    assert ledger.acquire(USER, NOW, minute) is None
    second = ledger.acquire(USER, NOW + minute, minute)
    assert second
    ledger.release(USER, first)
    assert ledger.acquire(USER, NOW + minute, minute) is None
    ledger.release(USER, second)
    assert ledger.acquire(USER, NOW + minute, minute)


def test_nothing_readable_is_stored(client: Client, vault: FirestoreVault) -> None:
    """Should encrypt everything personal, and ignore changes to an older version."""
    old = Connection(USER, "1", Participant(7, "1-9"), email=EMAIL, password=PASSWORD, session="session-1")
    vault.put(old)
    stored = str(client.collection("connections").document(USER).get().to_dict())
    assert not [x for x in (EMAIL, PASSWORD, "session-1", "1-9") if x in stored]
    assert vault.get(USER) == old

    new = Connection(USER, "2", Participant(7, "1-9"), email=EMAIL, password="new")
    vault.put(new)
    vault.mark_invalid(old)
    assert not vault.save_session(old, "session-1")
    assert vault.get(USER) == new
    assert vault.list_valid() == [USER]
    vault.mark_invalid(new)
    assert vault.list_valid() == []
    vault.delete(USER)
    assert not vault.save_session(new, "session-2")
    assert vault.get(USER) is None
