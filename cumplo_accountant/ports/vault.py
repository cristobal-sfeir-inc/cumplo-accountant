"""Port that keeps the access to each account."""

from typing import Protocol

from cumplo_accountant.models import Connection


class Vault(Protocol):
    """Keeps passwords and sessions, always encrypted."""

    def get(self, id_user: str) -> Connection | None:
        """Get the access to somebody's account."""
        ...

    def put(self, connection: Connection) -> None:
        """Save a new access, replacing the previous one."""
        ...

    def save_session(self, connection: Connection, session: str | None) -> bool:
        """
        Save a session, unless the access was replaced or removed.

        Return whether it was saved.

        """
        ...

    def mark_invalid(self, connection: Connection) -> None:
        """Stop using a password, unless the access was replaced or removed."""
        ...

    def delete(self, id_user: str) -> None:
        """Remove the access."""
        ...

    def list_valid(self) -> list[str]:
        """List the users whose account can be read."""
        ...
