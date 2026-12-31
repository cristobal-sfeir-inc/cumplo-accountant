"""
Sends orders to Cumplo.

An order is written before it's sent, and only who wrote it sends it, once. If what happened isn't clear, it's never
sent again: nothing else is invested until the investment appears in the account or a person closes it.

"""

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from logging import getLogger
from typing import NamedTuple

from cumplo_common.models import InvestmentRequest, InvestmentResult, InvestmentStatus, PrivateEvent

from cumplo_accountant.business.permission import find_objection, find_refusal
from cumplo_accountant.business.sync import RESERVATION, ConnectionReplacedError, Session
from cumplo_accountant.models import Connection, Credit, Opportunity, Order, OrderStatus
from cumplo_accountant.ports import (
    AccountSource,
    Announcer,
    Ledger,
    OrderBook,
    OrderRejectedError,
    SourceError,
    SyncQueue,
    Vault,
)

logger = getLogger(__name__)

CLOSABLE_AFTER = timedelta(minutes=5)
CURRENCY = "CLP"
MINIMUM_INVESTMENT = 100_000  # NOTE: Set by Cumplo, both for an order and for what it leaves in the opportunity
CLAIM_LASTS = timedelta(seconds=10)  # NOTE: A worker that was frozen for longer must not send
CLOSED_BY_USER = "Closed by the user"
SENDING_FOR = timedelta(minutes=2)  # NOTE: Longer than any request lasts
ANNOUNCED_FOR = timedelta(days=1)
MAX_WAIT = timedelta(days=1)


class BusyError(Exception):
    """Raised when the order must be tried again in a moment, and nothing was sent."""


class NotClosableError(Exception):
    """Raised when an order can't be closed by a person."""


class Objection(NamedTuple):
    """Why an order wasn't sent, and whether it's worth requesting it again."""

    reason: str
    retryable: bool = True


class OrderService:
    """The only one that invests."""

    def __init__(  # noqa: PLR0913, PLR0917
        self,
        source: AccountSource,
        vault: Vault,
        ledger: Ledger,
        book: OrderBook,
        announcer: Announcer,
        queue: SyncQueue,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        *,
        enabled: bool,
    ) -> None:
        self._source = source
        self._vault = vault
        self._ledger = ledger
        self._book = book
        self._announcer = announcer
        self._queue = queue
        self._clock = clock
        self._enabled = enabled

    def execute(self, id_user: str, request: InvestmentRequest) -> None:
        """
        Send an order if everything is still right, and announce what happened.

        Raises:
            BusyError: When the account is being read, or another order is being sent

        """
        if order := self._book.get(id_user, request.id):
            if self._is_being_sent(order):
                raise BusyError
            self._announce(id_user, self._close_if_abandoned(id_user, order))
            return

        if any(self._is_being_sent(x) for x in self._book.get_all(id_user)):
            raise BusyError

        if objection := self._find_early_objection(id_user, request):
            self._announce_blocked(id_user, request, objection)
            return

        if not (reservation := self._ledger.acquire(id_user, self._clock(), RESERVATION)):
            raise BusyError
        try:
            # NOTE: Another worker may have sent it while this one was waiting
            already_sent = self._book.get(id_user, request.id)
            objection = None if already_sent else self._check_and_send(id_user, request)
        finally:
            self._ledger.release(id_user, reservation)

        if objection:
            self._announce_blocked(id_user, request, objection)
        elif order := self._book.get(id_user, request.id):
            self._announce(id_user, order)
        # NOTE: To confirm it, or to decide the next one with the real balance. Not when Cumplo is failing
        if not objection or objection.retryable:
            self._queue.add(id_user)

    def close(self, id_user: str, id_order: int, *, invested: bool) -> OrderStatus:
        """
        Close an order that isn't clear, after somebody looked for it at Cumplo.

        Raises:
            NotClosableError: When it's clear, or when there's no reading that would show it

        """
        order = self._book.get(id_user, id_order)
        if not order or order.status not in {OrderStatus.ACCEPTED, OrderStatus.UNKNOWN}:
            raise NotClosableError("There's no unclear order with that ID")
        state = self._ledger.get_state(id_user)
        if not state or not state.as_of or state.as_of - order.created_at < CLOSABLE_AFTER:
            raise NotClosableError("It was sent too recently. Wait for the next reading of the account")
        status = OrderStatus.CONFIRMED if invested else OrderStatus.REJECTED
        self._announce(id_user, self._settle(id_user, order, status, CLOSED_BY_USER))
        return status

    def reconcile(self, id_user: str) -> None:
        """Compare the orders with the investments in the latest reading, and announce the recent ones."""
        now, credits_ = self._clock(), self._ledger.get_credits(id_user)
        for order in self._book.get_all(id_user):
            if self._is_being_sent(order):
                continue
            current = self._close_if_abandoned(id_user, order)
            if current.status is not OrderStatus.CONFIRMED and is_confirmed(current, credits_):
                if current.reason == CLOSED_BY_USER:
                    logger.error(f"Order {current.id} of {id_user} needs attention: it was closed, but it was invested")
                current = self._settle(id_user, current, OrderStatus.CONFIRMED)
            elif current.status is OrderStatus.ACCEPTED and now - current.created_at > MAX_WAIT:
                logger.error(f"Order {current.id} of {id_user} needs attention: it was accepted, but it isn't there")
            if now - current.updated_at <= ANNOUNCED_FOR:
                self._announce(id_user, current)

    def _find_early_objection(self, id_user: str, request: InvestmentRequest) -> Objection | None:
        """Get why an order can't be sent, before asking Cumplo for anything."""
        if not self._enabled:
            return Objection("Investing is switched off", retryable=False)
        if self._clock() >= request.expires_at:
            return Objection("It expired")
        permission, orders = self._book.get_permission(id_user), self._book.get_all(id_user)
        if reason := find_refusal(permission, request.amount):
            return Objection(reason, retryable=False)
        reason = find_objection(permission, orders)
        return Objection(reason) if reason else None

    def _check_and_send(self, id_user: str, request: InvestmentRequest) -> Objection | None:
        """Send an order, or return why it wasn't."""
        connection = self._vault.get(id_user)
        if not connection or not connection.valid:
            return Objection("The account isn't connected", retryable=False)

        session = Session(self._source, self._vault, connection)
        try:
            opportunity = session.read(lambda x: self._source.get_opportunity(x, request.id))
            credits_ = session.read(lambda x: self._source.get_credits(x, connection.participant))
            snapshot = session.read(lambda x: self._source.get_snapshot(x, connection.participant))
        except (SourceError, ConnectionReplacedError) as error:
            # NOTE: The client already tried several times, and trying again would log in again
            return Objection(f"Cumplo couldn't be read: {type(error).__name__}", retryable=False)
        committed = get_committed(self._book.get_all(id_user), credits_)
        if objection := find_change(request, opportunity, credits_, snapshot.balance - committed):
            return Objection(objection)

        now = self._clock()
        if now >= request.expires_at:
            return Objection("It expired")
        order = Order(id=request.id, amount=request.amount, created_at=now, updated_at=now)
        if objection := self._book.claim(id_user, order):
            return Objection(objection)
        self._send(id_user, session, connection, order)
        return None

    def _send(self, id_user: str, session: Session, connection: Connection, order: Order) -> None:
        """
        Send an order that was just written.

        Nothing here may be repeated.

        """
        if self._clock() - order.created_at > CLAIM_LASTS:
            self._settle(id_user, order, OrderStatus.REJECTED, "It took too long, so it wasn't sent")
            return
        try:
            session.send(lambda x: self._source.invest(x, connection.participant, order.id, order.amount))
        except OrderRejectedError as error:
            self._settle(id_user, order, OrderStatus.REJECTED, str(error))
        except Exception as error:
            # NOTE: Whatever it was, Cumplo may have invested the money
            self._settle(id_user, order, OrderStatus.UNKNOWN, f"{type(error).__name__}: {error}")
        else:
            self._settle(id_user, order, OrderStatus.ACCEPTED)

    def _is_being_sent(self, order: Order) -> bool:
        """Whether some worker may still be sending it."""
        return order.status is OrderStatus.SENDING and self._clock() - order.created_at <= SENDING_FOR

    def _close_if_abandoned(self, id_user: str, order: Order) -> Order:
        """Note that it isn't known what happened, if the worker that was sending it died."""
        if order.status is not OrderStatus.SENDING:
            return order
        return self._settle(id_user, order, OrderStatus.UNKNOWN, "It was interrupted")

    def _settle(self, id_user: str, order: Order, status: OrderStatus, reason: str | None = None) -> Order:
        """Note what happened to an order."""
        now = self._clock()
        self._book.settle(id_user, order.id, status, now, reason)
        if status is OrderStatus.UNKNOWN:
            # NOTE: An alarm fires with this message
            logger.error(f"Order {order.id} of {id_user} needs attention: {reason}")
        else:
            logger.info(f"Order {order.id} of {id_user} is {status}")
        return order.model_copy(update={"status": status, "reason": reason, "updated_at": now})

    def _announce(self, id_user: str, order: Order) -> None:
        """Announce what happened to an order that was sent."""
        status = InvestmentStatus(order.status.value)
        result = InvestmentResult(id=order.id, status=status, reason=order.reason, at=order.updated_at)
        self._announcer.announce(id_user, PrivateEvent.INVESTMENT_SETTLED, result)

    def _announce_blocked(self, id_user: str, request: InvestmentRequest, objection: Objection) -> None:
        """Announce that an order wasn't sent."""
        logger.info(f"Order {request.id} of {id_user} wasn't sent: {objection.reason}")
        status, (reason, retryable) = InvestmentStatus.BLOCKED, objection
        result = InvestmentResult(id=request.id, status=status, reason=reason, retryable=retryable, at=self._clock())
        self._announcer.announce(id_user, PrivateEvent.INVESTMENT_SETTLED, result)


def find_change(
    request: InvestmentRequest, opportunity: Opportunity, credits_: list[Credit], available: float
) -> str | None:
    """Get what makes an order impossible or worse than when it was decided."""
    left = opportunity.remaining - request.amount
    changes = {
        "It isn't in Chilean pesos": opportunity.currency != CURRENCY,
        "The amount is under the minimum": request.amount < MINIMUM_INVESTMENT,
        "There isn't enough left in the opportunity": left < 0 or 0 < left < MINIMUM_INVESTMENT,
        "The return is lower": opportunity.irr < request.irr,
        "The schedule changed": opportunity.installments != request.installments
        or opportunity.due_date != date.fromisoformat(request.due_date[:10]),
        "It's already invested": any(x.id_operation == request.id for x in credits_),
        "The balance isn't enough": available < request.amount + request.entry_fee,
    }
    return next((reason for reason, applies in changes.items() if applies), None)


def get_committed(orders: list[Order], credits_: list[Credit]) -> int:
    """
    Get the money of the accepted orders that aren't in the account yet.

    It isn't known when Cumplo takes it from the balance, so it may be counted twice for a moment.

    """
    known = {x.id_operation for x in credits_}
    return sum(x.amount for x in orders if x.status is OrderStatus.ACCEPTED and x.id not in known)


def is_confirmed(order: Order, credits_: list[Credit]) -> bool:
    """
    Whether the investment is in the account.

    There was none when it was sent, so two of them mean that somebody has to look at it.

    """
    found = [x for x in credits_ if x.id_operation == order.id]
    return len(found) == 1 and found[0].amount == order.amount
