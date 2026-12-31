"""Ports kept in memory."""

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from cumplo_accountant.business.permission import find_objection, use
from cumplo_accountant.models import Connection, Credit, Loss, Movement, Order, OrderStatus, Permission, PortfolioState


class MemoryVault:
    def __init__(self) -> None:
        self.connections: dict[str, Connection] = {}

    def get(self, id_user: str) -> Connection | None:
        return self.connections.get(id_user)

    def put(self, connection: Connection) -> None:
        self.connections[connection.id_user] = connection

    def save_session(self, connection: Connection, session: str | None) -> bool:
        return self._change(connection, session=session)

    def mark_invalid(self, connection: Connection) -> None:
        self._change(connection, valid=False, session=None)

    def delete(self, id_user: str) -> None:
        self.connections.pop(id_user, None)

    def list_valid(self) -> list[str]:
        return [k for k, v in self.connections.items() if v.valid]

    def _change(self, connection: Connection, **changes: Any) -> bool:
        current = self.connections.get(connection.id_user)
        if not current or current.version != connection.version:
            return False
        self.connections[connection.id_user] = replace(current, **changes)
        return True


class MemoryLedger:
    def __init__(self) -> None:
        self.states: dict[str, PortfolioState] = {}
        self.reservations: dict[str, tuple[str, datetime]] = {}
        self.credits: dict[int, Credit] = {}
        self.movements: dict[int, Movement] = {}
        self.losses: dict[int, Loss] = {}
        self.written: list[int] = []

    def open(self, id_user: str, id_participant: int) -> bool:
        return self.states.setdefault(id_user, PortfolioState(id_participant=id_participant)).id_participant == (
            id_participant
        )

    def get_state(self, id_user: str) -> PortfolioState | None:
        return self.states.get(id_user)

    def update_state(self, id_user: str, **changes: Any) -> None:
        self.states[id_user] = self.states[id_user].model_copy(update=changes)

    def request(self, id_user: str, at: datetime, interval: timedelta) -> bool:
        state = self.states[id_user]
        if state.requested_at and at - state.requested_at < interval:
            return False
        state.requested_at = at
        return True

    def acquire(self, id_user: str, at: datetime, duration: timedelta) -> str | None:
        if id_user not in self.states or (id_user in self.reservations and self.reservations[id_user][1] > at):
            return None
        self.reservations[id_user] = "reservation", at + duration
        return "reservation"

    def release(self, id_user: str, reservation: str) -> None:
        assert self.reservations.pop(id_user)[0] == reservation

    def get_credits(self, id_user: str) -> list[Credit]:
        return [x.model_copy(deep=True) for x in self.credits.values()]

    def get_credit(self, id_user: str, id_credit: int) -> Credit | None:
        return self.credits.get(id_credit)

    def save_credits(self, id_user: str, credits_: list[Credit]) -> None:
        self.written += [x.id for x in credits_]
        self.credits |= {x.id: Credit.model_validate(x.json()) for x in credits_}

    def get_movements(self, id_user: str) -> list[Movement]:
        return list(self.movements.values())

    def save_movements(self, id_user: str, movements: list[Movement]) -> None:
        self.movements |= {x.id: x for x in movements}

    def get_losses(self, id_user: str) -> dict[int, Loss]:
        return self.losses

    def save_loss(self, id_user: str, loss: Loss) -> None:
        self.losses[loss.id_credit] = loss

    def delete_loss(self, id_user: str, id_credit: int) -> None:
        self.losses.pop(id_credit, None)

    def delete(self, id_user: str) -> None:
        for collection in (self.states, self.credits, self.movements, self.losses, self.reservations):
            collection.clear()


class MemoryOrderBook:
    def __init__(self) -> None:
        self.permission = Permission()
        self.orders: dict[int, Order] = {}

    def get_permission(self, id_user: str) -> Permission:
        return self.permission

    def set_permission(self, id_user: str, permission: Permission) -> None:
        self.permission = permission

    def get(self, id_user: str, id_order: int) -> Order | None:
        return self.orders.get(id_order)

    def get_all(self, id_user: str) -> list[Order]:
        return list(self.orders.values())

    def claim(self, id_user: str, order: Order) -> str | None:
        if objection := find_objection(self.permission, self.orders.values(), order):
            return objection
        self.orders[order.id], self.permission = order, use(self.permission)
        return None

    def settle(self, id_user: str, id_order: int, status: OrderStatus, at: datetime, reason: str | None = None) -> None:
        order = self.orders[id_order]
        if order.status.can_become(status):
            self.orders[id_order] = order.model_copy(update={"status": status, "reason": reason, "updated_at": at})
