"""Requests readings and announces events through Pub/Sub."""

from cumplo_common.integrations.cloud_pubsub import CloudPubSub
from cumplo_common.models import BaseModel, PrivateEvent, PublicEvent

from cumplo_accountant.utils.constants import SYNC_TOPIC


class PubSubSyncQueue:
    """Publishes one message for each reading."""

    def add(self, id_user: str) -> None:  # noqa: PLR6301
        """Request the reading of somebody's account."""
        CloudPubSub.publish(content={}, topic=SYNC_TOPIC, id_user=id_user)


class PubSubAnnouncer:
    """Publishes each event to the topic with its name."""

    def announce(self, id_user: str, event: PrivateEvent | PublicEvent, content: BaseModel) -> None:  # noqa: PLR6301
        """Announce an event of somebody's portfolio."""
        CloudPubSub.publish(content=content.json(), topic=event.value, id_user=id_user)
