"""
Understands what Cumplo answers to an investment.

Only answers that were seen in a real investment belong here. Any other means that it isn't known what happened.

"""

import json
from collections.abc import Callable
from http import HTTPStatus

import httpx
from pydantic import ValidationError

from cumplo_accountant.ports import OrderRejectedError, SourceFormatError

from .schemas import InvestmentSchema

type Recognizer = Callable[[httpx.Response], bool]

GATHERING = "RECAUDACION"


def is_investment(response: httpx.Response) -> bool:
    """Whether Cumplo answered with the investment that was ordered, as it did on 2026-12-31."""
    if response.status_code != HTTPStatus.OK:
        return False
    try:
        order = json.loads(response.request.content)["data"]
        made = InvestmentSchema.model_validate_json(response.content)
    except (ValidationError, ValueError, KeyError, TypeError):
        return False
    is_same = (str(made.id_operation), made.amount) == (order["operacion"], order["monto"])
    return is_same and made.status == GATHERING and made.rejection is None


ACCEPTED: list[Recognizer] = [is_investment]
# NOTE: Empty until a real refusal is observed. Until then, it stops the rest until a person looks at it
REJECTED: list[Recognizer] = []


def check(response: httpx.Response) -> None:
    """
    Do nothing if the investment was accepted.

    Raises:
        OrderRejectedError: When it was explicitly refused
        SourceFormatError: When the answer isn't known

    """
    if any(recognize(response) for recognize in ACCEPTED):
        return
    if any(recognize(response) for recognize in REJECTED):
        raise OrderRejectedError(f"Cumplo answered {response.status_code}")
    raise SourceFormatError(f"The investment answered {response.status_code}, which isn't known")
