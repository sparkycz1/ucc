"""Per-IP rate limiting for the login endpoints, backed by Redis.

This is deliberately separate from the existing per-*account* lockout in
`app.auth.login` (`User.failed_login_attempts`/`locked_until`): that one
protects a single account from being guessed, but has no limit on how many
*different* usernames one source can try. This closes that gap with a
coarse, high-limit-by-design per-IP cap — meant to blunt obviously abusive
volume (credential stuffing, username enumeration at scale), not to
inconvenience a legitimate user who mistypes a password a few times or a
shared office/VPN egress IP with several people logging in.

Uses `app.state.redis` — a plain `redis.asyncio.Redis` pool opened once in
`app.main`'s lifespan, so a burst of login attempts doesn't open a fresh
connection per request. It hits the same Redis *server* the Celery queue
uses, but shares nothing else with it: this is a plain counter with a TTL, no
queue involvement whatsoever.
"""

from __future__ import annotations

from collections.abc import Awaitable
from typing import Any, Protocol

# INCR and EXPIRE as one step. Two separate commands could leave a counter
# without a TTL (a crash or a lost connection in between), and that network
# would then stay locked out for good. `TTL < 0` also repairs a counter an
# older version left behind that way.
_INCR_WITH_TTL = """
local current = redis.call('INCR', KEYS[1])
if redis.call('TTL', KEYS[1]) < 0 then
  redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return current
"""


class _RedisLike(Protocol):
    def eval(self, script: str, numkeys: int, *keys_and_args: Any) -> Awaitable[Any]:
        """Redis EVAL."""


async def check_rate_limit(
    redis: _RedisLike, key: str, *, limit: int, window_seconds: int
) -> bool:
    """Increment `key`'s counter and return whether it's still within `limit`.

    A fixed-window counter, not a true sliding window — good enough for
    "stop obviously abusive volume" and much cheaper than a sorted-set
    sliding window."""
    return int(await redis.eval(_INCR_WITH_TTL, 1, key, window_seconds)) <= limit
