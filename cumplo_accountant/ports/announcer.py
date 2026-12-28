"""Port that announces what happened to a portfolio."""

from typing import Protocol

from cumplo_common.models import BaseModel, PublicEvent


class Announcer(Protocol):
    """
    Tells the rest of the system about something.

    Repeating it is harmless.

    """

    def announce(self, id_user: str, event: PublicEvent, content: BaseModel) -> None:
        """Announce an event of somebody's portfolio."""
        ...
