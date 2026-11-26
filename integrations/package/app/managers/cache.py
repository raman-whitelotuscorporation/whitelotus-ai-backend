"""Simple Redis JSON cache for integration API responses."""
from __future__ import annotations
import json
import logging
import redis.asyncio as aioredis
from package.app.settings import settings

logger = logging.getLogger(__name__)
_redis: aioredis.Redis | None = None


def get_redis() -> aioredis.Redis:
    global _redis
    if _redis is None:
        _redis = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
    return _redis


async def cache_get(key: str) -> list | dict | None:
    try:
        val = await get_redis().get(key)
        return json.loads(val) if val else None
    except Exception as e:
        logger.warning("Cache get error: %s", e)
        return None


async def cache_set(key: str, value: list | dict, ttl: int = 0) -> None:
    try:
        await get_redis().setex(key, ttl or settings.CACHE_TTL, json.dumps(value))
    except Exception as e:
        logger.warning("Cache set error: %s", e)


async def cache_delete(key: str) -> None:
    """Drop a cached response so the next read reflects a just-completed write."""
    try:
        await get_redis().delete(key)
    except Exception as e:
        logger.warning("Cache delete error: %s", e)


async def oauth_state_set(state: str, data: dict, ttl: int = 600) -> None:
    """Store OAuth PKCE state in Redis (TTL=10min — survives container restarts)."""
    try:
        await get_redis().setex(f"oauth:state:{state}", ttl, json.dumps(data))
    except Exception as e:
        logger.warning("oauth_state_set error: %s", e)


async def oauth_state_pop(state: str) -> dict | None:
    """Atomically get-and-delete OAuth state from Redis."""
    key = f"oauth:state:{state}"
    try:
        val = await get_redis().getdel(key)
        return json.loads(val) if val else None
    except Exception as e:
        logger.warning("oauth_state_pop error: %s", e)
        return None


async def oauth_code_set(code: str, token: str, ttl: int = 300) -> None:
    """Store opaque code → access_token in Redis (TTL=5min)."""
    try:
        await get_redis().setex(f"oauth:code:{code}", ttl, token)
    except Exception as e:
        logger.warning("oauth_code_set error: %s", e)


async def oauth_code_pop(code: str) -> str | None:
    """Atomically get-and-delete opaque code from Redis."""
    key = f"oauth:code:{code}"
    try:
        val = await get_redis().getdel(key)
        return val or None
    except Exception as e:
        logger.warning("oauth_code_pop error: %s", e)
        return None


async def token_set(user_id: str, plugin: str, token: str) -> None:
    """Persist a per-user OAuth refresh token with no expiry."""
    try:
        await get_redis().set(f"{plugin}:token:{user_id}", token)
    except Exception as e:
        logger.warning("Token set error: %s", e)


async def token_get(user_id: str, plugin: str) -> str:
    """Retrieve a per-user OAuth refresh token, or empty string."""
    try:
        val = await get_redis().get(f"{plugin}:token:{user_id}")
        return val or ""
    except Exception as e:
        logger.warning("Token get error: %s", e)
        return ""
