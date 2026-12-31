"""
Dependencies injected into the routers.

This is where the ports get their adapters.

"""

from functools import lru_cache
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from google.cloud.firestore import Client

from cumplo_accountant.business.alerts import AlertService
from cumplo_accountant.business.orders import OrderService
from cumplo_accountant.business.sync import Synchronizer
from cumplo_accountant.integrations.cumplo import CumploAccountSource, CumploClient
from cumplo_accountant.integrations.cumplo.client import build_http
from cumplo_accountant.integrations.firestore import FirestoreLedger, FirestoreOrderBook, FirestoreVault
from cumplo_accountant.integrations.pubsub import PubSubAnnouncer, PubSubSyncQueue
from cumplo_accountant.models import PortfolioState
from cumplo_accountant.ports import AccountSource, Announcer, Ledger, OrderBook, SyncQueue, Vault
from cumplo_accountant.utils.constants import (
    ACCOUNTS_DATABASE,
    CUMPLO_API_HOST,
    INVESTING_ENABLED,
    PASSWORDS_ENCRYPTION_KEY,
    PROJECT_ID,
)


@lru_cache(maxsize=1)
def _get_database() -> Client:
    """Get the database, sharing its connections."""
    return Client(project=PROJECT_ID or None, database=ACCOUNTS_DATABASE)


@lru_cache(maxsize=1)
def get_source() -> AccountSource:
    """Get the source of accounts, sharing its connections."""
    return CumploAccountSource(CumploClient(build_http(CUMPLO_API_HOST)))


@lru_cache(maxsize=1)
def get_vault() -> Vault:
    """Get where the passwords are kept."""
    return FirestoreVault(_get_database(), PASSWORDS_ENCRYPTION_KEY)


@lru_cache(maxsize=1)
def get_ledger() -> Ledger:
    """Get where the portfolios are kept."""
    return FirestoreLedger(_get_database())


@lru_cache(maxsize=1)
def get_book() -> OrderBook:
    """Get where the orders are kept."""
    return FirestoreOrderBook(_get_database())


def get_queue() -> SyncQueue:
    """Get where readings are requested."""
    return PubSubSyncQueue()


def get_announcer() -> Announcer:
    """Get who tells the rest of the system."""
    return PubSubAnnouncer()


def get_id_user(request: Request) -> str:
    """Get who makes the request."""
    return str(request.state.user.id)


CurrentUser = Annotated[str, Depends(get_id_user)]
CurrentSource = Annotated[AccountSource, Depends(get_source)]
CurrentVault = Annotated[Vault, Depends(get_vault)]
CurrentLedger = Annotated[Ledger, Depends(get_ledger)]
CurrentQueue = Annotated[SyncQueue, Depends(get_queue)]
CurrentBook = Annotated[OrderBook, Depends(get_book)]
CurrentAnnouncer = Annotated[Announcer, Depends(get_announcer)]


def get_synchronizer(source: CurrentSource, vault: CurrentVault, ledger: CurrentLedger) -> Synchronizer:
    """Get who reads the accounts."""
    return Synchronizer(source, vault, ledger)


def get_orders(  # noqa: PLR0913, PLR0917
    source: CurrentSource,
    vault: CurrentVault,
    ledger: CurrentLedger,
    book: CurrentBook,
    announcer: CurrentAnnouncer,
    queue: CurrentQueue,
) -> OrderService:
    """Get who sends the orders."""
    return OrderService(source, vault, ledger, book, announcer, queue, enabled=INVESTING_ENABLED)


def get_alerts(ledger: CurrentLedger, announcer: CurrentAnnouncer) -> AlertService:
    """Get who decides what to announce."""
    return AlertService(ledger, announcer)


def get_state(id_user: CurrentUser, ledger: CurrentLedger) -> PortfolioState:
    """Get how up to date the portfolio is, which must have been read at least once."""
    state = ledger.get_state(id_user)
    if not state:
        raise HTTPException(404, detail="There's no Cumplo account connected")
    if not state.as_of:
        raise HTTPException(404, detail=state.error or "The account hasn't been read yet. Try again in a minute")
    return state


CurrentSynchronizer = Annotated[Synchronizer, Depends(get_synchronizer)]
CurrentOrders = Annotated[OrderService, Depends(get_orders)]
CurrentAlerts = Annotated[AlertService, Depends(get_alerts)]
CurrentState = Annotated[PortfolioState, Depends(get_state)]
