"""Port that requests readings."""

from typing import Protocol


class SyncQueue(Protocol):
    """Requests that are attended later, outside the current one."""

    def add(self, id_user: str) -> None:
        """Request the reading of somebody's account."""
        ...
