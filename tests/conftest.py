import os

from cryptography.fernet import Fernet

# NOTE: Must be set before the application is imported
os.environ.setdefault("IS_TESTING", "1")
os.environ.setdefault("CUMPLO_BASE_URL", "https://example.com/simulador")
os.environ.setdefault("PASSWORDS_ENCRYPTION_KEY", Fernet.generate_key().decode())

from datetime import UTC, datetime, timedelta

import pytest
from tenacity import wait_none

from cumplo_accountant.business.connection import connect
from cumplo_accountant.business.sync import Synchronizer
from cumplo_accountant.integrations.cumplo import CumploAccountSource, CumploClient
from cumplo_accountant.integrations.cumplo.client import build_http
from tests.fake_cumplo import EMAIL, PASSWORD, FakeCumplo
from tests.memory import MemoryLedger, MemoryVault

USER = "01HZZZZZZZZZZZZZZZZZZZZZZZ"


class Clock:
    """Time that only advances when it's told to, or when somebody pauses."""

    def __init__(self) -> None:
        self.now = datetime(2027, 1, 4, 12, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class System:
    """The service connected to a fake Cumplo."""

    def __init__(self) -> None:
        self.cumplo, self.vault, self.ledger, self.clock = FakeCumplo(), MemoryVault(), MemoryLedger(), Clock()
        http = build_http("https://cumplo.test", self.cumplo.transport)
        self.source = CumploAccountSource(CumploClient(http, wait=wait_none()))
        self.sync = Synchronizer(self.source, self.vault, self.ledger, self.clock, self.clock.advance)

    def connect(self) -> None:
        connect(self.source, self.vault, self.ledger, USER, EMAIL, PASSWORD)
        self.cumplo.requests.clear()


@pytest.fixture
def system() -> System:
    return System()
