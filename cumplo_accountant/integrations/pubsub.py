"""Requests readings through Pub/Sub."""

from cumplo_common.integrations.cloud_pubsub import CloudPubSub

from cumplo_accountant.utils.constants import SYNC_TOPIC


class PubSubSyncQueue:
    """Publishes one message for each reading."""

    def add(self, id_user: str) -> None:  # noqa: PLR6301
        """Request the reading of somebody's account."""
        CloudPubSub.publish(content={}, topic=SYNC_TOPIC, id_user=id_user)
