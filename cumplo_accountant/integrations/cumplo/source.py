"""Source of accounts backed by Cumplo's API."""

from datetime import date
from typing import Any

from pydantic import BaseModel, ValidationError

from cumplo_accountant.models import Credit, CreditDetail, Estimate, Opportunity, Participant, Snapshot
from cumplo_accountant.ports import MovementPage, SourceFormatError

from . import answers, mapper
from .client import CumploClient
from .schemas import (
    BalanceList,
    ConditionsSchema,
    CreditPage,
    DetailSchema,
    MovementList,
    OpportunitySchema,
    ParticipantList,
    SimulationSchema,
    SummarySchema,
)

COUNTRY = "CL"
CURRENCY = "CLP"
PAGE_SIZE = 100
MAX_PAGES = 100


class CumploAccountSource:
    """Reads accounts from Cumplo, and invests."""

    def __init__(self, client: CumploClient) -> None:
        self._client = client

    def login(self, email: str, password: str) -> str:
        """Log in once, without trying again, and return the session."""
        return self._client.login(email, password)

    def get_participants(self, session: str) -> list[Participant]:
        """Get who can invest with the account."""
        answer = self._parse(ParticipantList, self._client.get("session", f"/session/bootstrap/{COUNTRY}", session))
        return [Participant(id=x.id, rut=x.rut) for x in answer.items]

    def get_snapshot(self, session: str, participant: Participant) -> Snapshot:
        """Get the totals of the account."""
        balances = self._client.get("balances", f"/portfolio/balances/{COUNTRY}/{participant.rut}", session)
        summary = self._client.get("summary", f"/portfolio/summary/{participant.id}/{CURRENCY}", session)
        return mapper.to_snapshot(self._parse(SummarySchema, summary), self._parse(BalanceList, balances))

    def get_credits(self, session: str, participant: Participant) -> list[Credit]:
        """
        Get every credit, without its detail.

        Raises:
            SourceFormatError: When any is missing

        """
        credits_: dict[int, Credit] = {}
        for page in range(1, MAX_PAGES + 1):
            params: dict[str, str | int] = {"page": page, "per_page": PAGE_SIZE, "search": "", "moneda": CURRENCY}
            data = self._client.get("credits", f"/investments/{COUNTRY}/{participant.rut}", session, params)
            answer = self._parse(CreditPage, data)
            credits_ |= {x.id: mapper.to_credit(x) for x in answer.items}
            if page >= answer.pages:
                if len(credits_) != answer.total:
                    raise SourceFormatError(f"The list has {len(credits_)} credits and announces {answer.total}")
                return list(credits_.values())
        raise SourceFormatError("The list of credits doesn't end")

    def get_detail(self, session: str, participant: Participant, credit: Credit) -> CreditDetail:
        """Get the detail of a credit."""
        status = mapper.NAME_BY_STATUS[credit.status]
        path = f"/investments/{participant.rut}/{credit.id}/{credit.id_operation}/{status}"
        answer = self._parse(DetailSchema, self._client.get("detail", path, session))
        if answer.id_operation != credit.id_operation:
            raise SourceFormatError("The detail belongs to another credit")
        return mapper.to_detail(answer)

    def get_movements(self, session: str, participant: Participant, page: int) -> MovementPage:
        """Get a page of movements, because Cumplo answers 400 to a page after the last one."""
        params: dict[str, str | int] = {"page": page, "per_page": PAGE_SIZE, "moneda": CURRENCY}
        data = self._client.get("movements", f"/portfolio/movements/{COUNTRY}/{participant.rut}", session, params)
        answer = self._parse(MovementList, data)
        try:
            movements = [mapper.to_movement(x) for x in answer.movements]
        except ValueError:
            raise SourceFormatError("A movement has an unknown date format") from None
        return MovementPage(movements, is_last=page * PAGE_SIZE >= answer.total)

    def get_opportunity(self, session: str, id_operation: int) -> Opportunity:
        """Get the current conditions of an opportunity, because Cumplo answers 400 once it's closed."""
        path = f"/investments/opportunity/{id_operation}/{COUNTRY}/history"
        answer = self._parse(OpportunitySchema, self._client.get("opportunity", path, session))
        return mapper.to_opportunity(id_operation, answer)

    def get_estimate(self, session: str, credit: Credit) -> Estimate:
        """Get what an investment is expected to earn, with the same simulation that Cumplo shows before investing."""
        path = f"/investments/opportunity/{credit.id_operation}/{COUNTRY}/history"
        conditions = self._parse(ConditionsSchema, self._client.get("opportunity", path, session))
        payload = {
            "id_operacion": credit.id_operation,
            "monto_simulacion": credit.amount,
            "plazo": conditions.term,
            "tasa_anual": conditions.annual_rate,
            "cuotas": conditions.installments,
            "fecha_vencimiento": conditions.due_date,
        }
        path = f"/simulator/{conditions.product}/{COUNTRY}/{CURRENCY}"
        answer = self._parse(SimulationSchema, self._client.simulate(path, session, payload))
        return Estimate(profit=round(answer.profit), due_date=date.fromisoformat(conditions.due_date[:10]))

    def invest(self, session: str, participant: Participant, id_operation: int, amount: int) -> None:
        """
        Invest, with a single request that is never repeated.

        If it raises anything other than `OrderRejectedError`, it isn't known whether the money was invested.

        """
        payload = {"operacion": str(id_operation), "monto": amount, "inversionista": participant.rut}
        answers.check(self._client.invest(session, payload))

    @staticmethod
    def _parse[Schema: BaseModel](schema: type[Schema], data: Any) -> Schema:
        """Validate an answer, naming only the wrong fields because their values are personal."""
        try:
            return schema.model_validate(data)
        except ValidationError as error:
            fields = sorted({f"{'.'.join(map(str, x['loc']))} ({x['type']})" for x in error.errors()})
            raise SourceFormatError(f"{schema.__name__} is not valid: {', '.join(fields[:5])}") from None
