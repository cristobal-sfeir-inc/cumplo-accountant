"""Keeps the access to each account in `connections/{id_user}`, with the password and the session encrypted."""

from typing import Any

from cryptography.fernet import Fernet
from google.cloud.firestore import Client, FieldFilter, Transaction
from google.cloud.firestore import transactional as run_in_transaction

from cumplo_accountant.models import Connection, Participant


class FirestoreVault:
    """Access to the accounts, kept in Firestore."""

    def __init__(self, client: Client, key: str) -> None:
        self._client = client
        self._cipher = Fernet(key)
        self._connections = client.collection("connections")

    def get(self, id_user: str) -> Connection | None:
        """Get the access to somebody's account."""
        if not (data := self._connections.document(id_user).get().to_dict()):
            return None
        return Connection(
            id_user=id_user,
            version=data["version"],
            participant=Participant(id=data["id_participant"], rut=self._decrypt(data["rut"])),
            email=self._decrypt(data["email"]),
            password=self._decrypt(data["password"]),
            session=self._decrypt(data["session"]) if data["session"] else None,
            valid=data["valid"],
        )

    def put(self, connection: Connection) -> None:
        """Save a new access, replacing the previous one."""
        self._connections.document(connection.id_user).set({
            "version": connection.version,
            "id_participant": connection.participant.id,
            "rut": self._encrypt(connection.participant.rut),
            "email": self._encrypt(connection.email),
            "password": self._encrypt(connection.password),
            "session": self._encrypt(connection.session) if connection.session else None,
            "valid": connection.valid,
        })

    def save_session(self, connection: Connection, session: str | None) -> bool:
        """
        Save a session, unless the access was replaced or removed.

        Return whether it was saved.

        """
        return self._change(connection, {"session": self._encrypt(session) if session else None})

    def mark_invalid(self, connection: Connection) -> None:
        """Stop using a password, unless the access was replaced or removed."""
        self._change(connection, {"valid": False, "session": None})

    def delete(self, id_user: str) -> None:
        """Remove the access."""
        self._connections.document(id_user).delete()

    def list_valid(self) -> list[str]:
        """List the users whose account can be read."""
        valid = FieldFilter("valid", "==", value=True)
        return [x.id for x in self._connections.where(filter=valid).select([]).stream()]

    def _change(self, connection: Connection, changes: dict[str, Any]) -> bool:
        """Change some fields, only if the access is still the same."""
        document = self._connections.document(connection.id_user)

        @run_in_transaction
        def change(transaction: Transaction) -> bool:
            data = document.get(transaction=transaction).to_dict()
            if not data or data["version"] != connection.version:
                return False
            transaction.update(document, changes)
            return True

        return change(self._client.transaction())

    def _encrypt(self, value: str) -> str:
        """Encrypt a text."""
        return self._cipher.encrypt(value.encode()).decode()

    def _decrypt(self, value: str) -> str:
        """Decrypt a text."""
        return self._cipher.decrypt(value.encode()).decode()
