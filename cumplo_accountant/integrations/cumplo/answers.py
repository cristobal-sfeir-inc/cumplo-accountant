"""
Understands what Cumplo answers to an investment.

Only answers that were seen in a real investment belong here. Any other means that it isn't known what happened.

"""

from collections.abc import Callable

import httpx

from cumplo_accountant.ports import OrderRejectedError, SourceFormatError

type Recognizer = Callable[[httpx.Response], bool]

# NOTE: Empty until the first real investment is observed, so every order stops the rest until a person looks at it
ACCEPTED: list[Recognizer] = []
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
