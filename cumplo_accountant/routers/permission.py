"""What the system may invest for the user, and what it sent."""

from http import HTTPStatus

from cumplo_common.models import BaseModel
from fastapi import APIRouter, HTTPException
from pydantic import ConfigDict, Field

from cumplo_accountant.business.orders import NotClosableError
from cumplo_accountant.dependencies import CurrentBook, CurrentOrders, CurrentUser
from cumplo_accountant.models import Permission

router = APIRouter(prefix="/portfolio/orders")


class PermissionChange(BaseModel):
    """
    What the system may invest.

    Everything must be said, so that nothing is unlimited by mistake.

    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool
    maximum_per_order: int = Field(gt=0)
    orders_left: int | None = Field(ge=0)  # Null means that there's no maximum


class Closing(BaseModel):
    """What somebody saw at Cumplo about an order."""

    invested: bool


@router.get("")
def _get_orders(id_user: CurrentUser, book: CurrentBook) -> dict:
    """Get the permission and every order sent, the latest first."""
    orders = sorted(book.get_all(id_user), key=lambda x: x.created_at, reverse=True)
    return {"permission": book.get_permission(id_user).model_dump(), "orders": [x.json() for x in orders]}


@router.put("/permission")
def _set_permission(id_user: CurrentUser, payload: PermissionChange, book: CurrentBook) -> dict:
    """Replace what the system may invest."""
    book.set_permission(id_user, Permission.model_validate(payload.model_dump()))
    return payload.model_dump()


@router.post("/{id_order}/close")
def _close(id_order: int, id_user: CurrentUser, payload: Closing, orders: CurrentOrders) -> dict:
    """
    Close an order that isn't clear, after looking for it at Cumplo.

    It allows investing again, but that order is never sent again.

    """
    try:
        return {"status": orders.close(id_user, id_order, invested=payload.invested)}
    except NotClosableError as error:
        raise HTTPException(HTTPStatus.CONFLICT, detail=str(error)) from None
