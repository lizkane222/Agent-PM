"""
Live activity-feed publishing.

Call publish_activity_event() from anywhere in the backend to:
  1. Save an AgentActivityEvent to the database.
  2. Push it to the owner's Channels group ``feed-<user_id>``, which only that user's
     authenticated ActivityFeedConsumer WebSocket joins.

This replaced a Twilio Sync list. A Sync access token's grant covers the whole Sync
service (it cannot be scoped to one list), so handing one to a browser let any
signed-in user read every other user's feed. Nothing here talks to Twilio now.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer

logger = logging.getLogger(__name__)

MAX_TITLE_CHARS = 300
MAX_DETAIL_CHARS = 2000
MAX_METADATA_BYTES = 4000


def feed_group_name(user_id: int) -> str:
    """The one Channels group a user's feed travels on."""
    return f"feed-{int(user_id)}"


def _bounded_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    try:
        if len(json.dumps(metadata, default=str)) <= MAX_METADATA_BYTES:
            return metadata
    except (TypeError, ValueError):
        pass
    return {}


def publish_activity_event(
    user,
    event_type: str,
    title: str,
    detail: str = "",
    metadata: dict[str, Any] | None = None,
) -> None:
    """
    Persist an AgentActivityEvent and push it to the owner's live-feed group.

    The push never raises (only logs); the DB write is unchanged. It needs a thread with no
    running event loop (every existing caller is synchronous).
    """
    from .models import AgentActivityEvent

    metadata = metadata or {}

    event = AgentActivityEvent.objects.create(
        user=user,
        event_type=event_type,
        title=title,
        detail=detail,
        metadata=metadata,
    )

    try:
        layer = get_channel_layer()
        if layer is None:
            return
        payload = {
            "id": event.pk,
            "event_type": event_type,
            "title": (title or "")[:MAX_TITLE_CHARS],
            "detail": (detail or "")[:MAX_DETAIL_CHARS],
            "metadata": _bounded_metadata(metadata),
            "created_at": event.created_at.isoformat(),
        }
        async_to_sync(layer.group_send)(
            feed_group_name(user.pk), {"type": "feed.event", "event": payload}
        )
    except Exception as exc:  # noqa: BLE001 — a live push must never break the caller
        logger.warning("Failed to publish activity event %s to the live feed: %s", event.pk, type(exc).__name__)
