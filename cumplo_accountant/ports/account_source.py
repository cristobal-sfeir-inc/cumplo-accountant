"""Port through which the business logic reads somebody's account."""

from typing import NamedTuple, Protocol

from cumplo_accountant.models import Credit, CreditDetail, Estimate, Movement, Opportunity, Participant, Snapshot


class SourceError(Exception):
    """Raised when the account can't be read."""

    reason = "Cumplo couldn't be read"


class SourceUnavailableError(SourceError):
    """Raised when the failure may be temporary."""

    reason = "Cumplo is not available"


class SourceBlockedError(SourceError):
    """Raised when requests are refused, whoever makes them."""

    reason = "Cumplo is refusing our requests"


class SourceFormatError(SourceError):
    """Raised when an answer isn't what we expect."""

    reason = "Cumplo answered something unexpected"


class SessionExpiredError(SourceError):
    """Raised when a new login is needed."""

    reason = "The session was closed by Cumplo"


class LoginRejectedError(SourceError):
    """Raised only when the email or password is explicitly refused."""

    reason = "Cumplo rejected the email or password"


class OrderRejectedError(SourceError):
    """Raised only when Cumplo explicitly refuses to invest, so that it's certain that nothing was invested."""

    reason = "Cumplo rejected the investment"


class MovementPage(NamedTuple):
    """Some of the movements, the latest first."""

    movements: list[Movement]
    is_last: bool


class AccountSource(Protocol):
    """
    Origin of the information of an account.

    Every method may raise `SourceError`. All of them only read, except `invest`.

    """

    def login(self, email: str, password: str) -> str:
        """Log in once, without trying again, and return the session."""
        ...

    def get_participants(self, session: str) -> list[Participant]:
        """Get who can invest with the account."""
        ...

    def get_snapshot(self, session: str, participant: Participant) -> Snapshot:
        """Get the totals of the account."""
        ...

    def get_credits(self, session: str, participant: Participant) -> list[Credit]:
        """
        Get every credit, without its detail.

        It fails if any is missing.

        """
        ...

    def get_detail(self, session: str, participant: Participant, credit: Credit) -> CreditDetail:
        """Get the detail of a credit."""
        ...

    def get_movements(self, session: str, participant: Participant, page: int) -> MovementPage:
        """Get a page of movements, which must not be after the last one."""
        ...

    def get_opportunity(self, session: str, id_operation: int) -> Opportunity:
        """Get the current conditions of an opportunity, which fails if it's no longer open."""
        ...

    def get_estimate(self, session: str, credit: Credit) -> Estimate:
        """Get what an investment is expected to earn, which fails if the opportunity is no longer open."""
        ...

    def invest(self, session: str, participant: Participant, id_operation: int, amount: int) -> None:
        """
        Invest, with a single request that is never repeated.

        If it raises anything other than `OrderRejectedError`, it isn't known whether the money was invested.

        """
        ...
