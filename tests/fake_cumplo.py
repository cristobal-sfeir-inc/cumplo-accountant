"""Imitation of Cumplo with invented accounts, which can fail in many ways."""

from collections import Counter
from collections.abc import Callable
from typing import Any

import httpx

EMAIL, PASSWORD = "someone@example.com", "invented-password"
RUT, ID_PARTICIPANT = "1-9", 77
PAGE_SIZE = 100

Failure = Callable[[httpx.Request], httpx.Response | None]


def payment(id_: int, capital: float, interest: float, late: float = 0, at: str = "2026-12-01") -> dict[str, Any]:
    """Build a payment whose parts add up."""
    fee, vat = round(interest * 0.1), round(interest * 0.019)
    return {
        "id": id_,
        "fecha_dispersion": f"{at}T15:00:00.000Z",
        "monto_abonar_saldo": capital + interest + late - fee - vat,
        "capital": capital,
        "interes_ordinario_inversionista": interest,
        "interes_moratorio_inversionista": late,
        "interes_compensatorio_inversionista": 0,
        "fee_salida_inversionista": fee,
        "iva_inversionista": vat,
        "ir_inversionista": None,
        "fine_amount": late,
    }


def installment(number: int, due: str, capital: float, net: float, **changes: Any) -> dict[str, Any]:
    """Build an installment that hasn't been paid."""
    return {
        "cuota": number,
        "fechaVencimiento": due,
        "capital": capital,
        "interes": net - capital,
        "interesPorMora": 0,
        "recibe": net,
        "origen": "pendiente",
        "estado": "Pendiente",
        **changes,
    }


class FakeCumplo:
    """Server with one account."""

    def __init__(self) -> None:
        self.password = PASSWORD
        self.participants = [(ID_PARTICIPANT, RUT)]
        self.credits: dict[int, dict[str, Any]] = {}
        self.details: dict[int, dict[str, Any]] = {}
        self.movements: list[dict[str, Any]] = []
        self.balance = 250_000
        self.sessions: set[str] = set()
        self.logins = 0
        self.requests: Counter[str] = Counter()
        self.failures: dict[str, Failure] = {}
        self.announced: int | None = None
        self.cookies_received: list[str] = []
        self.transport = httpx.MockTransport(self._answer)

    def add(  # noqa: PLR0913, PLR0917
        self,
        id_: int,
        status: str = "ACTIVADA",
        amount: float = 100_000,
        outstanding: float | None = None,
        payments: list[dict[str, Any]] | None = None,
        installments: list[dict[str, Any]] | None = None,
        operation: int | None = None,
        **changes: Any,
    ) -> None:
        """Add or replace a credit."""
        finished = status in {"PAGADA", "RECHAZADA"}
        self.credits[id_] = {
            "id": id_,
            "id_operacion": operation or 1000 + id_,
            "solicitante": "Borrower",
            "pagador": "Payer",
            "producto": "ANTICIPO_FACTURA",
            "fecha": "2026-11-02",
            "amount": amount,
            "capital_insoluto": amount if outstanding is None else outstanding,
            "dias_en_mora": 5 if status == "MORA" else 0,
            "estado": status,
            **changes,
        }
        schedule = installments or ([] if finished else [installment(1, "2027-02-01", amount, amount * 1.05)])
        self.details[id_] = {
            "inversion": {"id": ""},
            "oportunidad": {
                "id_operacion": operation or 1000 + id_,
                "fecha_pago_factura": "2027-02-01",
                "tir": "12.5%",
            },
            "inversion_a_la_fecha": {"comision_entrada": 500},
            "pagos": {"detalle_pagos": payments or []},
            "cronograma_retornos": {"items": schedule},
            "historial_status_inversiones": {
                "data": [
                    {"attributes": {"status": status, "fecha_cambio_status": f"2026-12-{day:02}T00:00:00.000Z"}}
                    for day in range(1, 20)
                ]
            },
        }

    def expire_sessions(self) -> None:
        """Close every session."""
        self.sessions.clear()

    @property
    def invested(self) -> float:
        """What is invested according to Cumplo."""
        return sum(x["capital_insoluto"] for x in self.credits.values() if x["estado"] in {"ACTIVADA", "MORA"})

    def _answer(self, request: httpx.Request) -> httpx.Response:
        name, body = self._route(request)
        self.requests[name] += 1
        self.cookies_received.append(request.headers.get("cookie", ""))
        if (failure := self.failures.get(name)) and (response := failure(request)) is not None:
            return response
        return self._log_in(request) if name == "login" else self._read(request, body)

    def _log_in(self, request: httpx.Request) -> httpx.Response:
        self.logins += 1
        if self.password.encode() not in request.content:
            return httpx.Response(401, json={"error": "Unauthorized"})
        self.sessions.add(token := f"session-{self.logins}")
        return httpx.Response(200, json={"user": {"id": 1}}, headers={"set-cookie": f"bff_session={token}; Path=/"})

    def _read(self, request: httpx.Request, body: Callable[[], Any]) -> httpx.Response:
        if request.headers.get("cookie", "").removeprefix("bff_session=") not in self.sessions:
            return httpx.Response(401)
        answer = body()
        return httpx.Response(200, json=answer) if answer is not None else httpx.Response(400)

    def _route(self, request: httpx.Request) -> tuple[str, Callable[[], Any]]:  # noqa: PLR0911
        path, page = request.url.path.removeprefix("/inversionistas"), int(request.url.params.get("page", 1))
        parts = path.strip("/").split("/")
        if path == "/auth/login":
            return "login", dict
        if path.startswith("/session"):
            return "session", self._get_session
        if path.startswith("/portfolio/balances"):
            balances = [{"currencyCode": "CLP", "balance": self.balance}, {"currencyCode": "USD", "balance": 12.5}]
            return "balances", lambda: {"balances": balances}
        if path.startswith("/portfolio/summary"):
            return "summary", self._get_summary
        if path.startswith("/portfolio/movements"):
            return "movements", lambda: self._get_movements(page)
        if path.startswith("/investments/CL/"):
            return "credits", lambda: self._get_credits(page)
        assert parts[0] == "investments"
        assert self.credits[int(parts[2])]["estado"] == parts[4], "Cumplo answers 400 with the wrong status"
        return "detail", lambda: self.details[int(parts[2])]

    def _get_session(self) -> dict[str, Any]:
        return {
            "participants": {
                "data": [{"id": x, "attributes": {"numero_identificador": y}} for x, y in self.participants]
            }
        }

    def _get_summary(self) -> dict[str, Any]:
        amounts = {"saldoCumplo": self.balance, "inversiones": self.invested, "tokens": 7, "pendienteTransferencia": 0}
        amounts["total"] = sum(amounts.values())
        return {"summary": {k: {"raw": v} for k, v in amounts.items()}}

    def _get_credits(self, page: int) -> dict[str, Any]:
        items = sorted(self.credits.values(), key=lambda x: -x["id"])
        total = len(items) if self.announced is None else self.announced
        pagination = {"cantidadPaginas": -(-len(items) // PAGE_SIZE), "total": total}
        return {"data": {"inversiones": self._page(items, page), "meta": {"paginacion": pagination}}}

    def _get_movements(self, page: int) -> dict[str, Any] | None:
        if page > 1 and not self._page(self.movements, page):
            return None
        return {"movements": self._page(self.movements, page), "pagination": {"total": len(self.movements)}}

    @staticmethod
    def _page(items: list[dict[str, Any]], page: int) -> list[dict[str, Any]]:
        return items[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]
