"""Something-changed-go-check push notifications over Redis pub/sub —
what makes a Fabric's inventory/update panels refresh the moment a
background job finishes, instead of waiting out their htmx polling
interval (see `app/web/routes/live_ws.py`, the WebSocket that relays these
to the browser, and `app/web/static/js/live-updates.js`, the client that
turns one into an htmx re-fetch of the matching panel).

Deliberately minimal: a published message carries only a `kind` — never
inventory data. A client that receives one just re-triggers the matching
htmx panel's own `hx-get` (still permission/scope-checked exactly like its
periodic poll already was); this channel is a doorbell, not a data feed,
so there's nothing sensitive in it and no risk of a push payload drifting
out of sync with what a fresh fetch would show.

Called from two different worlds: the FastAPI process (which has a
long-lived `app.state.redis`) and Celery worker processes (separate OS
processes entirely, each running these jobs' `asyncio.run(...)` wrapper —
see `app.tasks.jobs`'s module docstring); `app.core.redis_client` gives each
the connection that suits it, so this module stays usable from anywhere
without a FastAPI request/app in scope.
"""

from __future__ import annotations

import json
import logging

from app.core.redis_client import redis_connection

logger = logging.getLogger(__name__)

_CHANNEL_PREFIX = "ucc:live:fabric:"

# The finite set of "something changed" hints a client understands — see
# app/web/static/js/live-updates.js. Keeping this closed (rather than any
# free-form string) means a typo here fails loudly in review, not silently
# as a push nothing on the client ever matches.
Kind = str
KIND_INVENTORY = "inventory"
KIND_UPDATES = "updates"


def channel_for(fabric_id: str) -> str:
    return f"{_CHANNEL_PREFIX}{fabric_id}"


async def publish_fabric_event(fabric_id: str, kind: Kind) -> None:
    """Best-effort — a failed publish just means the affected panel waits
    for its own polling fallback to catch up a little later. Never worth
    failing (or even slowing down) the actual job over, so every error is
    caught and logged, not raised."""
    try:
        async with redis_connection() as client:
            await client.publish(channel_for(fabric_id), json.dumps({"kind": kind}))
    except Exception:  # noqa: BLE001 - best-effort, see docstring
        logger.warning("live_updates: failed to publish %r for fabric %s", kind, fabric_id)
