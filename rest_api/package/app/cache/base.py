"""
Redis async cache base — used by OTP and refresh token caches.
Uses a module-level singleton via a getter function to avoid
dangerous global state mutation (CWE global variable warning).
"""
from __future__ import annotations
import json
import logging
import redis.asyncio as aioredis
from package.app.settings import settings

logger = logging.getLogger(__name__)

_redis: aioredis.Redis | None = None


def get_redis() -> aioredis.Redis:
    """Return the module-level Redis singleton, creating it on first call."""
    global _redis
    if _redis is None:
        _redis = aioredis.from_url(
            settings.REDIS_URL,
            decode_responses=True,
            socket_connect_timeout=5,
            socket_timeout=5,
        )
    return _redis


async def close_cache() -> None:
    """Close the shared cache Redis client during gateway shutdown."""
    global _redis
    client, _redis = _redis, None
    if client is not None:
        try:
            await client.aclose()
        except Exception as exc:
            logger.debug("Cache Redis client close failed: %s", exc)


class AsyncRedisBase:
    def __init__(self, key: str, cache_timeout: int):
        self._prefix = key
        self._ttl = cache_timeout

    def _k(self, suffix: str) -> str:
        return f"{self._prefix}_{suffix}"

    async def set(self, key: str, value: dict) -> None:
        try:
            # json.dumps produces safe ASCII — no XSS risk when returned via JSONResponse
            await get_redis().setex(self._k(key), self._ttl, json.dumps(value))
        except Exception as e:
            logger.warning("Redis set error key=%s: %s", key, e)

    async def get(self, key: str) -> dict | None:
        try:
            val = await get_redis().get(self._k(key))
            return json.loads(val) if val else None
        except Exception as e:
            logger.warning("Redis get error key=%s: %s", key, e)
            return None

    async def pop(self, key: str) -> dict | None:
        """Atomically get and delete (GETDEL): only one concurrent caller can win."""
        try:
            val = await get_redis().getdel(self._k(key))
            return json.loads(val) if val else None
        except Exception as e:
            logger.warning("Redis pop error key=%s: %s", key, e)
            return None

    async def delete(self, key: str) -> None:
        try:
            await get_redis().delete(self._k(key))
        except Exception as e:
            logger.warning("Redis delete error key=%s: %s", key, e)

    async def delete_keys(self, pattern: str) -> None:
        try:
            r = get_redis()
            keys = [k async for k in r.scan_iter(f"{self._prefix}_{pattern}")]
            if keys:
                await r.delete(*keys)
        except Exception as e:
            logger.warning("Redis delete_keys error pattern=%s: %s", pattern, e)
