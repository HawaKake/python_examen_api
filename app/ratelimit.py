"""Limites de débit (XG-13, OWASP API4) : fenêtre fixe d'une minute, compteurs dans Redis.

Choix : Redis (INCR + EXPIRE, atomique, partagé entre toutes les instances de l'API).
Si Redis est indisponible on laisse passer (fail-open) : une panne du limiteur ne doit pas couper
les paiements ; l'incident est journalisé. Voir ADR.
"""

import logging
import time
from dataclasses import dataclass
from typing import Protocol

import redis.asyncio as aioredis

from app.config import settings
from app.errors import ApiError

log = logging.getLogger("ratelimit")
WINDOW_SECONDS = 60


@dataclass(frozen=True)
class Decision:
    allowed: bool
    retry_after: int


class RateLimiter(Protocol):
    async def hit(self, key: str, limit: int) -> Decision: ...


def _retry_after(now: float) -> int:
    return max(1, int(WINDOW_SECONDS - (now % WINDOW_SECONDS)))


class RedisRateLimiter:
    def __init__(self, url: str) -> None:
        self._client = aioredis.from_url(url, socket_connect_timeout=0.5, socket_timeout=0.5)

    async def hit(self, key: str, limit: int) -> Decision:
        now = time.time()
        bucket = f"rl:{key}:{int(now // WINDOW_SECONDS)}"
        try:
            pipe = self._client.pipeline()
            pipe.incr(bucket)
            pipe.expire(bucket, WINDOW_SECONDS + 5)
            count, _ = await pipe.execute()
        except Exception:  # noqa: BLE001
            log.warning("rate limiter unavailable, failing open")
            return Decision(True, 0)
        return Decision(int(count) <= limit, _retry_after(now))

    async def ping(self) -> bool:
        try:
            return bool(await self._client.ping())
        except Exception:  # noqa: BLE001
            return False


class MemoryRateLimiter:
    """Pour les tests."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    async def hit(self, key: str, limit: int) -> Decision:
        now = time.time()
        bucket = f"{key}:{int(now // WINDOW_SECONDS)}"
        self.counts[bucket] = self.counts.get(bucket, 0) + 1
        return Decision(self.counts[bucket] <= limit, _retry_after(now))


_limiter: RateLimiter | None = None


def get_rate_limiter() -> RateLimiter:
    global _limiter
    if _limiter is None:
        _limiter = (
            MemoryRateLimiter()
            if settings.rate_limit_backend == "memory"
            else RedisRateLimiter(settings.redis_url)
        )
    return _limiter


def rate_limited(retry_after: int) -> ApiError:
    return ApiError(
        429,
        "rate_limited",
        "Too many requests",
        "Rate limit exceeded",
        {"Retry-After": str(retry_after)},
    )


async def enforce(limiter: RateLimiter, key: str, limit: int) -> None:
    decision = await limiter.hit(key, limit)
    if not decision.allowed:
        raise rate_limited(decision.retry_after)
