"""One way to reach Redis for the small best-effort helpers (activity
marks, assessment slots, live-update publishes) that both the web process
and the Celery workers call.

The web process runs one event loop for its whole life, so it shares one
connection pool (`share`, set in `app.main`'s lifespan) — the activity
indicator alone asks several times per poll and per open tab. A worker runs
each job in its own short-lived `asyncio.run` loop, where a pool made in an
earlier loop is unusable, so there every block gets its own connection."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import redis.asyncio as aioredis

from app.core.config import get_settings

_shared: aioredis.Redis | None = None


def share(client: aioredis.Redis | None) -> None:
    global _shared
    _shared = client


@asynccontextmanager
async def redis_connection() -> AsyncIterator[aioredis.Redis]:
    if _shared is not None:
        yield _shared
        return
    client: aioredis.Redis = aioredis.from_url(get_settings().redis_url)
    try:
        yield client
    finally:
        await client.aclose()
