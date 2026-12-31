"""Decides what to read from each account, and what to keep."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from logging import getLogger
from time import sleep
from typing import Any

from cumplo_accountant.models import Connection, Credit, CreditDetail, Estimate, Movement, Snapshot
from cumplo_accountant.ports import (
    AccountSource,
    Ledger,
    LoginRejectedError,
    SessionExpiredError,
    SourceError,
    SourceFormatError,
    SourceUnavailableError,
    Vault,
)

logger = getLogger(__name__)

TIME_BUDGET = timedelta(minutes=4)
RESERVATION = timedelta(minutes=10)  # NOTE: Longer than the time that Cloud Run allows a request
SETTLING_PERIOD = timedelta(days=7)
PAUSE_SECONDS = 1.0
MAX_MOVEMENT_PAGES = 50
MAX_UNREADABLE_IN_A_ROW = 5
ROUNDING_TOLERANCE = 4  # NOTE: Eight amounts are rounded to whole pesos


class Outcome(StrEnum):
    """How a reading ended."""

    COMPLETE = "complete"
    PARTIAL = "partial"  # It ran out of time, and continues with another one
    FAILED = "failed"
    BUSY = "busy"
    NOT_CONNECTED = "not connected"


class ConnectionReplacedError(Exception):
    """Raised when somebody changed or removed the password during a reading."""


class Session:
    """Session of one account, which logs in at most once."""

    def __init__(self, source: AccountSource, vault: Vault, connection: Connection) -> None:
        self._source = source
        self._vault = vault
        self._connection = connection
        self._token = connection.session
        self._logged_in = False

    def read[Result](self, request: Callable[[str], Result]) -> Result:
        """Read something, with a new login if the session ended."""
        if not self._token:
            self._token = self._login()
        try:
            return request(self._token)
        except SessionExpiredError:
            if self._logged_in:
                raise
            self._token = self._login()
            return request(self._token)

    def send[Result](self, request: Callable[[str], Result]) -> Result:
        """
        Do something that must never be repeated, with a session that already worked.

        It never logs in, because then it would have to be repeated.

        """
        if not self._token:
            raise SessionExpiredError("There's no session")
        return request(self._token)

    def _login(self) -> str:
        """
        Log in and keep the session.

        Only an explicit rejection invalidates the password.

        """
        self._logged_in = True
        try:
            token = self._source.login(self._connection.email, self._connection.password)
        except LoginRejectedError:
            self._vault.mark_invalid(self._connection)
            raise
        if not self._vault.save_session(self._connection, token):
            raise ConnectionReplacedError
        return token


class Synchronizer:
    """Brings portfolios up to date."""

    def __init__(
        self,
        source: AccountSource,
        vault: Vault,
        ledger: Ledger,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        pause: Callable[[float], None] = sleep,
    ) -> None:
        self._source = source
        self._vault = vault
        self._ledger = ledger
        self._clock = clock
        self._pause = pause

    def run(self, id_user: str) -> Outcome:
        """Read an account, unless somebody else is doing it."""
        if not self._can_read(id_user):
            return Outcome.NOT_CONNECTED
        if not (reservation := self._ledger.acquire(id_user, self._clock(), RESERVATION)):
            return Outcome.BUSY

        try:
            # NOTE: Read again, because the previous worker may have changed the session
            if not (connection := self._vault.get(id_user)) or not connection.valid:
                return Outcome.NOT_CONNECTED
            return self._sync(connection)
        except ConnectionReplacedError:
            return Outcome.NOT_CONNECTED
        except SourceError as error:
            logger.warning(f"Reading of {id_user} failed with {type(error).__name__}: {error}")
            self._ledger.update_state(id_user, error=error.reason)
            return Outcome.FAILED
        finally:
            self._ledger.release(id_user, reservation)

    def _can_read(self, id_user: str) -> bool:
        """Check that there's a password that works."""
        connection = self._vault.get(id_user)
        return bool(connection and connection.valid)

    def _sync(self, connection: Connection) -> Outcome:
        """Read an account and keep what changed."""
        id_user, participant = connection.id_user, connection.participant
        deadline = self._clock() + TIME_BUDGET
        session = Session(self._source, self._vault, connection)

        state = self._ledger.get_state(id_user)
        is_first = not state or not state.as_of
        listed = session.read(lambda x: self._source.get_credits(x, participant))
        snapshot = session.read(lambda x: self._source.get_snapshot(x, participant))
        now = self._clock()
        pending = self._save_list(id_user, listed, now, is_first=is_first)
        self._sync_movements(session, connection)
        totals = {"snapshot": snapshot, "as_of": now, "reconciled": is_reconciled(snapshot, listed), "error": None}
        if is_first:
            # NOTE: The first reading takes many minutes, and the totals are already known
            self._ledger.update_state(id_user, unread_credits=len(pending), **totals)
        unread, finished = self._sync_details(session, connection, pending, deadline)
        self._ledger.update_state(id_user, unread_credits=unread, **totals)
        return Outcome.COMPLETE if finished else Outcome.PARTIAL

    def _save_list(self, id_user: str, listed: list[Credit], now: datetime, *, is_first: bool) -> list[Credit]:
        """Keep what the list says, and return the credits whose detail has to be read."""
        known = {x.id: x for x in self._ledger.get_credits(id_user)}
        if missing := known.keys() - {x.id for x in listed}:
            raise SourceFormatError(f"{len(missing)} known credits are missing from the list")

        current = [merge(known.get(x.id), x, now) for x in listed]
        for credit in current:
            if not is_first and credit.id not in known:
                credit.appeared_at = now
        pending = [x for x in current if needs_detail(known.get(x.id), x, now)]
        for credit in pending:
            credit.outdated = credit.status.is_final
        # NOTE: Saved before reading the details, so that the totals are right even if some can't be read
        self._ledger.save_credits(id_user, [x for x in current if x != known.get(x.id)])
        return pending

    def _sync_details(
        self, session: Session, connection: Connection, pending: list[Credit], deadline: datetime
    ) -> tuple[int, bool]:
        """
        Read the details, saving each one.

        Return how many are left, and whether there was time for all.

        """
        id_user, participant = connection.id_user, connection.participant
        # NOTE: Those that failed go last, so that they never prevent the rest from being read
        pending.sort(key=lambda x: (x.unreadable, not x.status.is_open, -x.invested_at.toordinal(), -x.id))
        unreadable = in_a_row = 0
        for index, credit in enumerate(pending):
            if self._clock() >= deadline:
                return len(pending) - index + unreadable, False
            if index:
                self._pause(PAUSE_SECONDS)
            try:
                detail = session.read(lambda x, credit=credit: self._source.get_detail(x, participant, credit))
            except SourceFormatError as error:
                logger.warning(f"Credit {credit.id} of {id_user} couldn't be read: {error}")
                unreadable, in_a_row = unreadable + 1, in_a_row + 1
                self._save_if_changed(id_user, credit, unreadable=True)
                if in_a_row >= MAX_UNREADABLE_IN_A_ROW:
                    raise SourceFormatError(f"{in_a_row} details in a row couldn't be read") from error
                continue
            in_a_row = 0
            check_payments(id_user, detail)
            now = self._clock()
            mark_new_payments(credit, detail, now)
            estimate = credit.estimate
            if credit.appeared_at and not detail.installments and not estimate and not credit.status.is_final:
                estimate = self._estimate(session, id_user, credit)
            # NOTE: A new credit is announced with its profit, so it counts since that's known
            appeared_at = now if credit.appeared_at and not credit.is_profit_known else credit.appeared_at
            changes = {"detail": detail, "estimate": estimate, "appeared_at": appeared_at}
            self._save_if_changed(id_user, credit, **changes, outdated=False, unreadable=False)
        return unreadable, True

    def _estimate(self, session: Session, id_user: str, credit: Credit) -> Estimate | None:
        """Get what a new credit is expected to earn, which isn't possible once the opportunity is closed."""
        try:
            return session.read(lambda x: self._source.get_estimate(x, credit))
        except (SourceFormatError, SourceUnavailableError) as error:
            logger.info(f"The profit of credit {credit.id} of {id_user} isn't known yet: {error}")
            return None

    def _save_if_changed(self, id_user: str, credit: Credit, **changes: Any) -> None:
        """Save a credit, unless the changes leave it as it was."""
        if (updated := credit.model_copy(update=changes)) != credit:
            self._ledger.save_credits(id_user, [updated])

    def _sync_movements(self, session: Session, connection: Connection) -> None:
        """
        Keep the new movements.

        Cumplo only shows the latest months, so older ones exist only here.

        """
        known = {x.id for x in self._ledger.get_movements(connection.id_user)}
        new: dict[int, Movement] = {}
        for page in range(1, MAX_MOVEMENT_PAGES + 1):
            read, is_last = session.read(
                lambda x, page=page: self._source.get_movements(x, connection.participant, page)
            )
            fresh = {x.id: x for x in read if x.id not in known and x.id not in new}
            new |= fresh
            if is_last or len(fresh) < len(read):
                break
        self._ledger.save_movements(connection.id_user, list(new.values()))


def check_payments(id_user: str, detail: CreditDetail) -> None:
    """Warn about the payments that don't match the sum of their parts."""
    for payment in detail.payments:
        if abs(payment.unexplained) > ROUNDING_TOLERANCE:
            logger.warning(f"Payment {payment.id} of {id_user} doesn't match the sum of its parts")


def mark_new_payments(known: Credit, detail: CreditDetail, now: datetime) -> None:
    """Note when each payment appeared, unless it's the first time that the credit is read."""
    seen = {x.id: x.seen_at for x in known.payments}
    for payment in detail.payments:
        payment.seen_at = seen.get(payment.id, now if known.detail else None)


def merge(known: Credit | None, listed: Credit, now: datetime) -> Credit:
    """Combine what the list says with what was already known."""
    if not known:
        return listed
    just_finished = listed.status.is_final and not known.status.is_final
    return listed.model_copy(
        update={
            "detail": known.detail,
            "estimate": known.estimate,
            "unreadable": known.unreadable,
            "appeared_at": known.appeared_at,
            "finished_at": now if just_finished else known.finished_at,
        }
    )


def needs_detail(known: Credit | None, current: Credit, now: datetime) -> bool:
    """
    Whether the detail of a credit may have changed.

    A finished one is read again for some days if part of the capital hasn't arrived.

    """
    if not known or not known.detail or known.detail.entry_fee is None:
        return True
    if known.outdated or known.status != current.status or not current.status.is_final:
        return True
    returned = sum(x.capital for x in known.payments)
    settling = bool(current.finished_at and now - current.finished_at < SETTLING_PERIOD)
    return settling and returned < current.amount


def is_reconciled(snapshot: Snapshot, credits_: list[Credit]) -> bool:
    """
    Whether the credits add up to the invested capital that Cumplo reports, to the peso.

    Cumplo counts an investment since it's made, although the credit hasn't started.

    """
    return abs(sum(x.committed for x in credits_) - snapshot.invested) < 1
