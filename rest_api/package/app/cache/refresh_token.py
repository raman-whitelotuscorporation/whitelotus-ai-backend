"""
Refresh token Redis cache.
Stores: {prefix}_{user_id}_{token} → {user_id}
"""
from __future__ import annotations
import logging
from package.app.cache.base import AsyncRedisBase
from package.app.settings import settings

logger = logging.getLogger(__name__)


class RefreshTokenCache(AsyncRedisBase):
    def __init__(self):
        super().__init__(
            key="wl_refresh",
            cache_timeout=60 * 60 * 24 * settings.REFRESH_TOKEN_EXPIRE_DAYS,
        )

    async def create(self, user_id: str, refresh_token: str) -> bool:
        """Store refresh token. Returns True on success, False if Redis is unavailable."""
        try:
            await self.set(f"{user_id}_{refresh_token}", {"user_id": user_id})
            # Verify the write succeeded by reading it back
            stored = await self.get(f"{user_id}_{refresh_token}")
            return stored is not None
        except Exception as exc:
            logger.error("RefreshTokenCache.create failed user_id=%s: %s", user_id, exc)
            return False

    async def retrive(self, user_id: str, refresh_token: str) -> dict | None:
        return await self.get(f"{user_id}_{refresh_token}")

    async def validate(self, user_id: str, refresh_token: str) -> dict | None:
        """Check existence without deleting — used before creating the new token."""
        return await self.get(f"{user_id}_{refresh_token}")

    async def consume(self, user_id: str, refresh_token: str) -> dict | None:
        """Validate and revoke in one atomic step so a token cannot be replayed."""
        return await self.pop(f"{user_id}_{refresh_token}")

    async def delete_if_exists(self, user_id: str, refresh_token: str) -> None:
        """Best-effort delete — used to roll back a newly stored token on failure."""
        await self.delete(f"{user_id}_{refresh_token}")

    async def delete_token(self, user_id: str, refresh_token: str) -> None:
        await self.delete(f"{user_id}_{refresh_token}")

    async def delete_user(self, user_id: str) -> None:
        await self.delete_keys(f"{user_id}_*")
