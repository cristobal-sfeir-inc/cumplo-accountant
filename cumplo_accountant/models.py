"""
Domain models of a person's portfolio.

Amounts are Chilean pesos.

"""

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum

from cumplo_common.models.base_model import BaseModel
from pydantic import Field

from cumplo_accountant.utils.constants import TIMEZONE


@dataclass(frozen=True)
class Participant:
    """Person or company that invests with an account."""

    id: int
    rut: str = field(repr=False)


@dataclass(frozen=True)
class Connection:
    """
    Access to somebody's Cumplo account.

    The version changes with each password, so that work started with an older one can't modify the new one.

    """

    id_user: str
    version: str
    participant: Participant
    email: str = field(repr=False)
    password: str = field(repr=False)
    session: str | None = field(default=None, repr=False)
    valid: bool = True


class CreditStatus(StrEnum):
    """Situation of a credit in which somebody invested."""

    PENDING = "PENDING"  # Still gathering investors
    ACTIVE = "ACTIVE"
    OVERDUE = "OVERDUE"
    PAID = "PAID"
    REJECTED = "REJECTED"  # It never started, and the money was returned

    @property
    def is_open(self) -> bool:
        """Whether there's money to be returned."""
        return self in {CreditStatus.ACTIVE, CreditStatus.OVERDUE}

    @property
    def is_final(self) -> bool:
        """Whether it won't change again."""
        return self in {CreditStatus.PAID, CreditStatus.REJECTED}


class Payment(BaseModel):
    """Money received from a credit."""

    id: int
    paid_at: datetime
    received: int
    capital: int
    ordinary_interest: int
    late_interest: int
    compensatory_interest: int
    exit_fee: int
    vat: int
    tax: int
    seen_at: datetime | None = None  # NOTE: Missing if it was already there the first time that the credit was read

    @property
    def date(self) -> date:
        """
        Day of the payment.

        Cumplo sends it as midnight UTC, which in Chile is still the day before.

        """
        return self.paid_at.astimezone(UTC).date()

    @property
    def unexplained(self) -> int:
        """Difference between what was received and the sum of its parts."""
        interest = self.ordinary_interest + self.late_interest + self.compensatory_interest
        return self.received - (self.capital + interest - self.exit_fee - self.vat - self.tax)


class Installment(BaseModel):
    """Part of the payment schedule of a credit."""

    number: int
    due_date: date
    capital: int
    interest: int
    late_interest: int
    net_amount: int
    pending: int  # NOTE: What's left to receive, after partial payments

    @property
    def is_paid(self) -> bool:
        """Whether nothing is left to receive."""
        return self.pending == 0


class StatusChange(BaseModel):
    """Moment when a credit changed its situation."""

    status: str
    at: datetime


class CreditDetail(BaseModel):
    """What is only known by opening a credit."""

    due_date: date | None = None
    annual_rate: float | None = None
    entry_fee: int | None = None  # NOTE: Charged when investing, apart from the payments. Missing if it wasn't read
    payments: list[Payment] = Field(default_factory=list)
    installments: list[Installment] = Field(default_factory=list)
    history: list[StatusChange] = Field(default_factory=list)


class Estimate(BaseModel):
    """What an investment is expected to earn, while its schedule isn't known."""

    profit: int
    due_date: date


class Credit(BaseModel):
    """Investment in a credit."""

    id: int
    id_operation: int  # NOTE: It repeats when somebody invests twice in the same opportunity
    borrower: str
    payer: str | None = None
    product: str
    invested_at: date
    amount: int
    outstanding: float  # NOTE: Cumplo keeps a value here after the credit ends. Use `owed`
    status: CreditStatus
    days_late: int = 0
    finished_at: datetime | None = None  # NOTE: Missing if it had already finished when it was first seen
    appeared_at: datetime | None = None  # NOTE: When its profit was known. Missing if it was there from the beginning
    detail: CreditDetail | None = None
    estimate: Estimate | None = None
    outdated: bool = False  # NOTE: It changed, and its detail hasn't been read since
    unreadable: bool = False  # NOTE: The last attempt to read its detail failed

    @property
    def owed(self) -> float:
        """Capital that hasn't been returned."""
        return self.outstanding if self.status.is_open else 0

    @property
    def committed(self) -> float:
        """Money that left the balance and hasn't been returned, even if the credit hasn't started."""
        return self.outstanding if self.status is CreditStatus.PENDING else self.owed

    @property
    def entry_fee(self) -> int:
        """What was charged for investing."""
        return (self.detail.entry_fee if self.detail else None) or 0

    @property
    def installments(self) -> list[Installment]:
        """Get the payment schedule, which may not be known at first."""
        return self.detail.installments if self.detail else []

    @property
    def is_profit_known(self) -> bool:
        """Whether it's known how much it will earn, even if it's an estimate."""
        return bool(self.installments or self.estimate)

    @property
    def payments(self) -> list[Payment]:
        """Everything received, in order."""
        return self.detail.payments if self.detail else []


class Opportunity(BaseModel):
    """Current conditions of a funding request that is still open."""

    id: int
    currency: str
    remaining: int
    irr: Decimal
    due_date: date
    installments: int


class OrderStatus(StrEnum):
    """
    What happened to an order that was sent.

    Those that aren't sent are never kept.

    """

    SENDING = "sending"  # Somebody is sending it, or died while doing it
    ACCEPTED = "accepted"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    UNKNOWN = "unknown"  # It may have been invested

    @property
    def is_unresolved(self) -> bool:
        """Whether nothing else can be sent until it's clear what happened."""
        return self in {OrderStatus.SENDING, OrderStatus.UNKNOWN}

    @property
    def is_final(self) -> bool:
        """Whether it's known what happened."""
        return self in {OrderStatus.CONFIRMED, OrderStatus.REJECTED}

    def can_become(self, status: "OrderStatus") -> bool:
        """
        Whether a change is possible.

        What is in the account always wins.

        """
        return not self.is_final or (self is OrderStatus.REJECTED and status is OrderStatus.CONFIRMED)


class Order(BaseModel):
    """Investment sent to Cumplo, or about to be."""

    id: int  # NOTE: Of the funding request, so that there's never more than one
    amount: int
    status: OrderStatus = OrderStatus.SENDING
    reason: str | None = None
    created_at: datetime
    updated_at: datetime


class Permission(BaseModel):
    """
    What the system may invest for somebody.

    Nothing, unless they say otherwise.

    """

    enabled: bool = False
    maximum_per_order: int | None = Field(default=None, gt=0)
    orders_left: int | None = Field(default=None, ge=0)  # Without a value, there's no maximum


class Loss(BaseModel):
    """Credit that somebody considers lost."""

    id_credit: int
    amount: int
    marked_at: datetime

    @property
    def date(self) -> date:
        """Day when it was marked, in Chile."""
        return self.marked_at.astimezone(TIMEZONE).date()


class Movement(BaseModel):
    """Change in the available money."""

    id: int
    at: datetime
    description: str
    amount: int  # NOTE: Positive when the balance goes up
    id_operation: int | None = None


class Snapshot(BaseModel):
    """Totals of an account, as reported by Cumplo."""

    balance: int
    in_transit: int
    invested: float
    tokens: int
    total: float
    other_currencies: dict[str, float] = Field(default_factory=dict)


class PortfolioState(BaseModel):
    """How up to date a portfolio is."""

    id_participant: int
    snapshot: Snapshot | None = None
    as_of: datetime | None = None
    reconciled: bool = False
    unread_credits: int = 0
    error: str | None = None
    requested_at: datetime | None = None
