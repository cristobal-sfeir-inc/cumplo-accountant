"""Cumplo's answers, only with the fields that are used."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any

from pydantic import AliasPath, BaseModel, BeforeValidator, Field

from cumplo_accountant.utils.constants import TIMEZONE


def _read_date(value: Any) -> Any:
    """Read a date that sometimes comes with its time."""
    if not isinstance(value, str) or "T" not in value:
        return value
    return datetime.fromisoformat(value).astimezone(TIMEZONE).date()


Day = Annotated[date, BeforeValidator(_read_date)]
Amount = Annotated[float, BeforeValidator(lambda x: 0 if x is None else x)]


class ParticipantSchema(BaseModel):
    """Person or company of an account."""

    id: int
    rut: str = Field(validation_alias=AliasPath("attributes", "numero_identificador"), min_length=2)


class ParticipantList(BaseModel):
    """Start of a session."""

    items: list[ParticipantSchema] = Field(validation_alias=AliasPath("participants", "data"))


class SummarySchema(BaseModel):
    """Totals in pesos."""

    balance: float = Field(validation_alias=AliasPath("summary", "saldoCumplo", "raw"))
    in_transit: float = Field(validation_alias=AliasPath("summary", "pendienteTransferencia", "raw"))
    invested: float = Field(validation_alias=AliasPath("summary", "inversiones", "raw"))
    tokens: float = Field(validation_alias=AliasPath("summary", "tokens", "raw"))
    total: float = Field(validation_alias=AliasPath("summary", "total", "raw"))


class BalanceSchema(BaseModel):
    """Money available in a currency."""

    currency: str = Field(validation_alias="currencyCode")
    amount: float = Field(validation_alias="balance")


class BalanceList(BaseModel):
    """Money available in every currency."""

    balances: list[BalanceSchema]


class OpportunitySchema(BaseModel):
    """Opportunity that is still open."""

    currency: str = Field(validation_alias=AliasPath("data", "attributes", "moneda"))
    remaining: float = Field(validation_alias=AliasPath("data", "attributes", "max_inversion"))
    irr: Decimal = Field(validation_alias=AliasPath("data", "attributes", "tir"))
    due_date: datetime = Field(validation_alias=AliasPath("data", "attributes", "fecha_vencimiento"))
    installments: int = Field(validation_alias=AliasPath("data", "attributes", "cuotas"))


class ConditionsSchema(BaseModel):
    """What Cumplo needs to simulate an investment in an opportunity."""

    product: str = Field(validation_alias=AliasPath("data", "attributes", "codigo_producto"))
    term: int = Field(validation_alias=AliasPath("data", "attributes", "plazo", "value"))
    annual_rate: float = Field(validation_alias=AliasPath("data", "attributes", "tasa_anual"))
    due_date: str = Field(validation_alias=AliasPath("data", "attributes", "fecha_vencimiento"), min_length=10)
    installments: int = Field(validation_alias=AliasPath("data", "attributes", "cuotas"))


class SimulationSchema(BaseModel):
    """Result of a simulation, with every fee already subtracted."""

    profit: float = Field(validation_alias=AliasPath("data", "attributes", "ganancia_liquida"))


class InvestmentSchema(BaseModel):
    """Investment that Cumplo just made."""

    id: int = Field(validation_alias=AliasPath("data", "id"))
    amount: int = Field(validation_alias=AliasPath("data", "attributes", "monto"))
    status: str = Field(validation_alias=AliasPath("data", "attributes", "status"))
    rejection: Any = Field(validation_alias=AliasPath("data", "attributes", "motivo_rechazo"))
    id_operation: int = Field(validation_alias=AliasPath("data", "attributes", "operacion", "data", "id"))


class CreditSchema(BaseModel):
    """Credit in the list."""

    id: int
    id_operacion: int
    solicitante: str
    pagador: str | None = None
    producto: str
    fecha: Day
    amount: float
    capital_insoluto: float
    dias_en_mora: int | None = None
    estado: str


class CreditPage(BaseModel):
    """Page of the list of credits."""

    items: list[CreditSchema] = Field(validation_alias=AliasPath("data", "inversiones"))
    pages: int = Field(validation_alias=AliasPath("data", "meta", "paginacion", "cantidadPaginas"))
    total: int = Field(validation_alias=AliasPath("data", "meta", "paginacion", "total"))


class PaymentSchema(BaseModel):
    """Payment received."""

    id: int
    fecha_dispersion: datetime
    monto_abonar_saldo: float
    capital: float
    interes_ordinario_inversionista: Amount
    interes_moratorio_inversionista: Amount
    interes_compensatorio_inversionista: Amount = 0
    fee_salida_inversionista: Amount
    iva_inversionista: Amount = 0
    ir_inversionista: Amount = 0


class PartialPayment(BaseModel):
    """Situation of an installment that was partially paid."""

    pendiente: float


class InstallmentSchema(BaseModel):
    """Installment of the schedule."""

    cuota: int
    fechaVencimiento: date  # noqa: N815
    capital: float
    interes: float
    interesPorMora: Amount = 0  # noqa: N815
    recibe: float
    origen: str
    pagoParcial: PartialPayment | None = None  # noqa: N815


class StatusSchema(BaseModel):
    """Situation of the credit at some point."""

    status: str = Field(validation_alias=AliasPath("attributes", "status"))
    at: datetime = Field(validation_alias=AliasPath("attributes", "fecha_cambio_status"))


class DetailSchema(BaseModel):
    """
    Detail of a credit.

    Its totals are ignored: they're wrong in old credits, and leave late interest out of the newer ones.

    """

    # NOTE: The ID of the investment comes empty in credits since 2025
    id_operation: int = Field(validation_alias=AliasPath("oportunidad", "id_operacion"))
    due_date: Day | None = Field(None, validation_alias=AliasPath("oportunidad", "fecha_pago_factura"))
    rate: str | None = Field(None, validation_alias=AliasPath("oportunidad", "tir"))
    # NOTE: Both are the fee charged when investing. The second one is for credits before 2025
    entry_fee: Amount = Field(0, validation_alias=AliasPath("inversion_a_la_fecha", "comision_entrada"))
    old_entry_fee: Amount = Field(0, validation_alias=AliasPath("inversion_a_la_fecha", "comision_cumplo"))
    payments: list[PaymentSchema] = Field(validation_alias=AliasPath("pagos", "detalle_pagos"))
    # NOTE: Credits before 2025 have neither of these
    installments: list[InstallmentSchema] = Field([], validation_alias=AliasPath("cronograma_retornos", "items"))
    history: list[StatusSchema] = Field([], validation_alias=AliasPath("historial_status_inversiones", "data"))


class MovementSchema(BaseModel):
    """Movement of the available money."""

    id: int
    date: str
    time: str
    description: str
    payment: Amount
    charge: Amount
    operationId: int | None = None  # noqa: N815


class MovementList(BaseModel):
    """Page of movements."""

    movements: list[MovementSchema]
    total: int = Field(validation_alias=AliasPath("pagination", "total"))
