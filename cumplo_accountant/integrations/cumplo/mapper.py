"""Translates Cumplo's answers into our models."""

import re
from datetime import datetime

from cumplo_common.models import CreditType

from cumplo_accountant.models import (
    Credit,
    CreditDetail,
    CreditStatus,
    Installment,
    Movement,
    Opportunity,
    Payment,
    Snapshot,
    StatusChange,
)
from cumplo_accountant.ports import SourceFormatError
from cumplo_accountant.utils.constants import TIMEZONE

from .schemas import (
    BalanceList,
    CreditSchema,
    DetailSchema,
    InstallmentSchema,
    MovementSchema,
    OpportunitySchema,
    PaymentSchema,
    StatusSchema,
    SummarySchema,
)

LOCAL_CURRENCY = "CLP"
PAID_ORIGIN = "pagado"
RUT_PATTERN = re.compile(r"\b[\d.]{7,}-?[\dkK]\b")
OPERATION_PATTERN = re.compile(r"Operaci[oó]n\s+#?(\d+)", re.IGNORECASE)

STATUS_BY_NAME = {
    "RECAUDACION": CreditStatus.PENDING,
    "ACTIVADA": CreditStatus.ACTIVE,
    "MORA": CreditStatus.OVERDUE,
    "PAGADA": CreditStatus.PAID,
    "RECHAZADA": CreditStatus.REJECTED,
}
NAME_BY_STATUS = {status: name for name, status in STATUS_BY_NAME.items()}

CREDIT_TYPE_BY_PRODUCT = {
    "ONE_SHOT": CreditType.WORKING_CAPITAL,
    "CAPITAL_TRABAJO": CreditType.WORKING_CAPITAL,
    "CREDITO_CONTRATO": CreditType.WORKING_CAPITAL,
    "CREDITO_ORDEN_COMPRA": CreditType.WORKING_CAPITAL,
    "EXTENSION_PLAZO_PAGO": CreditType.WORKING_CAPITAL,
    "PRONTO_PAGO": CreditType.FACTORING,
    "FACTURA_FUTURA": CreditType.FACTORING,
    "ANTICIPO_FACTURA": CreditType.FACTORING,
    "ANTICIPO_FACTURA_GP": CreditType.FACTORING,
    "ANTICIPO_RIEGO": CreditType.TREASURY_SUBSIDY,
    "ANTICIPO_SERVIU": CreditType.HUD_SUBSIDY,
}


def to_snapshot(summary: SummarySchema, balances: BalanceList) -> Snapshot:
    """Build the totals of an account."""
    return Snapshot(
        balance=round(summary.balance),
        in_transit=round(summary.in_transit),
        invested=summary.invested,
        tokens=round(summary.tokens),
        total=summary.total,
        other_currencies={x.currency: x.amount for x in balances.balances if x.currency != LOCAL_CURRENCY and x.amount},
    )


def to_credit(credit: CreditSchema) -> Credit:
    """
    Build a credit from the list.

    Raises:
        SourceFormatError: When its status is unknown, because it can't be told if the money is owed

    """
    if not (status := STATUS_BY_NAME.get(credit.estado)):
        raise SourceFormatError(f"Unknown credit status {credit.estado}")

    return Credit(
        id=credit.id,
        id_operation=credit.id_operacion,
        borrower=credit.solicitante,
        payer=credit.pagador or None,
        # NOTE: Credits before 2025 come with a description instead of a code
        product=CREDIT_TYPE_BY_PRODUCT.get(credit.producto, credit.producto),
        invested_at=credit.fecha,
        amount=round(credit.amount),
        outstanding=credit.capital_insoluto,
        status=status,
        days_late=credit.dias_en_mora or 0,
    )


def to_opportunity(id_operation: int, opportunity: OpportunitySchema) -> Opportunity:
    """Build the current conditions of an opportunity."""
    return Opportunity(
        id=id_operation,
        currency=opportunity.currency,
        remaining=int(opportunity.remaining),
        irr=opportunity.irr,
        due_date=opportunity.due_date.date(),
        installments=max(1, opportunity.installments),  # NOTE: Cumplo says 0 when everything is paid at the end
    )


def to_detail(detail: DetailSchema) -> CreditDetail:
    """Build the detail of a credit."""
    return CreditDetail(
        due_date=detail.due_date,
        annual_rate=_read_percentage(detail.rate),
        entry_fee=round(detail.entry_fee or detail.old_entry_fee),
        payments=sorted((_to_payment(x) for x in detail.payments), key=lambda x: (x.paid_at, x.id)),
        installments=sorted((_to_installment(x) for x in detail.installments), key=lambda x: x.number),
        history=_to_history(detail.history),
    )


def to_movement(movement: MovementSchema) -> Movement:
    """Build a movement, hiding the RUT that some descriptions include."""
    at = datetime.strptime(f"{movement.date} {movement.time}", "%d/%m/%Y %H:%M").replace(tzinfo=TIMEZONE)
    operation = OPERATION_PATTERN.search(movement.description)
    id_operation = movement.operationId or (int(operation[1]) if operation else None)
    description = movement.description if operation else RUT_PATTERN.sub("(RUT)", movement.description)
    return Movement(
        id=movement.id,
        at=at,
        description=description,
        amount=round(movement.payment - abs(movement.charge)),
        id_operation=id_operation,
    )


def _to_payment(payment: PaymentSchema) -> Payment:
    """
    Build a payment.

    Cumplo also sends `fine_amount`, which is part of the late interest and not an extra discount.

    """
    return Payment(
        id=payment.id,
        paid_at=payment.fecha_dispersion,
        received=round(payment.monto_abonar_saldo),
        capital=round(payment.capital),
        ordinary_interest=round(payment.interes_ordinario_inversionista),
        late_interest=round(payment.interes_moratorio_inversionista),
        compensatory_interest=round(payment.interes_compensatorio_inversionista),
        exit_fee=round(payment.fee_salida_inversionista),
        vat=round(payment.iva_inversionista),
        tax=round(payment.ir_inversionista),
    )


def _to_installment(installment: InstallmentSchema) -> Installment:
    """Build an installment."""
    if installment.origen == PAID_ORIGIN:
        pending = 0.0
    else:
        pending = installment.pagoParcial.pendiente if installment.pagoParcial else installment.recibe

    return Installment(
        number=installment.cuota,
        due_date=installment.fechaVencimiento,
        capital=round(installment.capital),
        interest=round(installment.interes),
        late_interest=round(installment.interesPorMora),
        net_amount=round(installment.recibe),
        pending=round(pending),
    )


def _to_history(statuses: list[StatusSchema]) -> list[StatusChange]:
    """Keep only the changes, because Cumplo repeats the status hundreds of times."""
    changes: list[StatusChange] = []
    for status in sorted(statuses, key=lambda x: x.at):
        name = STATUS_BY_NAME.get(status.status, status.status)
        if not changes or changes[-1].status != name:
            changes.append(StatusChange(status=name, at=status.at))
    return changes


def _read_percentage(value: str | None) -> float | None:
    """Read a percentage, such as 12.5%."""
    if not value:
        return None
    try:
        return float(value.replace("%", "").replace(",", ".").strip())
    except ValueError:
        return None
