from datetime import UTC, date, datetime

import pytest

from cumplo_accountant.business import portfolio
from cumplo_accountant.integrations.cumplo import mapper
from cumplo_accountant.integrations.cumplo.schemas import CreditSchema, DetailSchema
from cumplo_accountant.models import Credit, Loss
from tests.fake_cumplo import FakeCumplo, installment, payment

TODAY = date(2027, 1, 4)


def build(id_: int, *args: object, **kwargs: object) -> Credit:
    cumplo = FakeCumplo()
    cumplo.add(id_, *args, **kwargs)  # type: ignore[arg-type]
    credit = mapper.to_credit(CreditSchema.model_validate(cumplo.credits[id_]))
    credit.detail = mapper.to_detail(DetailSchema.model_validate(cumplo.details[id_]))
    return credit


@pytest.fixture
def credits_() -> list[Credit]:
    paid = {"origen": "pagado"}
    partial = {"origen": "pendiente", "pagoParcial": {"pagado": 30_000, "pendiente": 75_000}}
    return [
        build(1, installments=[
            installment(1, "2026-12-01", 50_000, 52_000, **paid),
            installment(2, "2027-01-04", 25_000, 26_000),
            installment(3, "2027-02-01", 25_000, 25_500),
        ], outstanding=50_000),
        build(2, "MORA", outstanding=71_000, pagador=None, installments=[
            installment(1, "2026-12-20", 100_000, 105_000, **partial)
        ]),
        build(3, "PAGADA", outstanding=100_000, payments=[payment(1, 100_000, 5_000)]),
        build(4, "RECHAZADA", outstanding=100_000),
        build(5, "RECAUDACION"),
    ]  # fmt: skip


def test_owed(credits_: list[Credit]) -> None:
    """Should count only open credits, after partial payments."""
    owed = portfolio.get_owed(credits_, {}, TODAY)
    assert (owed.capital, owed.capital_on_time, owed.capital_late) == (121_000, 50_000, 71_000)
    assert (owed.cash_to_come, owed.cash_on_time, owed.cash_late) == (126_500, 51_500, 75_000)
    assert (owed.credits_on_time, owed.credits_late, owed.credits_without_schedule) == (1, 1, 0)


def test_owed_without_what_was_lost(credits_: list[Credit]) -> None:
    """Should move the lost capital apart."""
    loss = Loss(id_credit=2, amount=71_000, marked_at=datetime.now(UTC))
    owed = portfolio.get_owed(credits_, {2: loss}, TODAY)
    assert (owed.capital, owed.capital_late, owed.cash_late) == (50_000, 0, 0)
    assert owed.capital_marked_as_lost == 71_000


def test_cashflow(credits_: list[Credit]) -> None:
    """
    Should group by month, with what is late apart.

    What is due today isn't late.

    """
    cashflow = portfolio.get_cashflow(credits_, {}, TODAY)
    assert cashflow.late == 75_000
    assert [(x.month, x.amount) for x in cashflow.months] == [("2027-01", 26_000), ("2027-02", 25_500)]
    owed = portfolio.get_owed(credits_, {}, TODAY)
    assert owed.cash_to_come == cashflow.late + sum(x.amount for x in cashflow.months)


def test_exposure(credits_: list[Credit]) -> None:
    """Should distribute all the capital."""
    exposure = portfolio.get_exposure(credits_, {})
    assert [(x.name, x.capital) for x in exposure.payers] == [("Unknown", 71_000), ("Payer", 50_000)]
    assert exposure.borrowers[0].percentage == 100


def test_nothing() -> None:
    """Should answer zeros to somebody without credits."""
    assert portfolio.get_owed([], {}, TODAY).cash_to_come == 0
    assert portfolio.get_exposure([], {}).borrowers == []
    assert portfolio.get_cashflow([], {}, TODAY).months == []


def test_payment_adds_up() -> None:
    """Should explain every peso, without counting the fine twice."""
    detail = build(1, payments=[payment(1, 100_000.4, 5_000.3, late=700.2)]).detail
    assert detail
    assert abs(detail.payments[0].unexplained) <= 1
    assert detail.payments[0].late_interest == 700


def test_history_keeps_only_changes() -> None:
    """Should summarize the hundreds of repeated statuses."""
    detail = build(1).detail
    assert detail
    assert [(x.status, x.at.day) for x in detail.history] == [("ACTIVE", 1)]


def test_credit_before_2025() -> None:
    """Should read a credit without a schedule or a history, and with a full date."""
    cumplo = FakeCumplo()
    cumplo.add(1, "PAGADA", producto="Crédito Directo", fecha="2021-07-02T23:30:00.000-04:00", payments=[
        payment(1, 100_000, 5_000)
    ])  # fmt: skip
    for key in ("cronograma_retornos", "historial_status_inversiones"):
        del cumplo.details[1][key]
    for key in ("iva_inversionista", "ir_inversionista", "interes_compensatorio_inversionista"):
        del cumplo.details[1]["pagos"]["detalle_pagos"][0][key]
    credit = mapper.to_credit(CreditSchema.model_validate(cumplo.credits[1]))
    assert (credit.invested_at, credit.product) == (date(2021, 7, 2), "Crédito Directo")
    detail = mapper.to_detail(DetailSchema.model_validate(cumplo.details[1]))
    assert (detail.installments, detail.payments[0].vat) == ([], 0)
