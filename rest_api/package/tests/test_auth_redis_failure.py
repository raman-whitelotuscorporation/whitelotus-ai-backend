"""
Regression tests for auth Redis-unavailability handling.

Root cause: RefreshTokenCache.create() silently swallowed Redis errors,
issuing a refresh token that could never be validated, causing every
subsequent /api/profile call to return 401.

Fix: create() now returns bool; AuthHandler.create_refresh_token raises
RuntimeError on failure; login/register/refresh return 503.
"""
from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, patch


class TestAuthRedisFailure:
    async def test_create_refresh_token_raises_on_redis_failure(self):
        """create_refresh_token must raise RuntimeError when Redis is unavailable."""
        from package.app.auth.auth_handler import AuthHandler
        from package.app.cache.refresh_token import RefreshTokenCache

        with patch.object(RefreshTokenCache, "create", new=AsyncMock(return_value=False)):
            with pytest.raises(RuntimeError, match="Session storage"):
                await AuthHandler.create_refresh_token("user-123")

    async def test_refresh_token_cache_create_returns_false_on_error(self):
        """RefreshTokenCache.create returns False when Redis set fails."""
        from package.app.cache.refresh_token import RefreshTokenCache

        cache = RefreshTokenCache()
        with patch.object(cache, "set", new=AsyncMock(side_effect=Exception("Redis down"))):
            result = await cache.create("user-123", "token-abc")
        assert result is False

    async def test_refresh_token_cache_create_returns_false_when_not_stored(self):
        """RefreshTokenCache.create returns False when get-back returns None."""
        from package.app.cache.refresh_token import RefreshTokenCache

        cache = RefreshTokenCache()
        with patch.object(cache, "set", new=AsyncMock()), \
             patch.object(cache, "get", new=AsyncMock(return_value=None)):
            result = await cache.create("user-123", "token-abc")
        assert result is False

    async def test_refresh_token_cache_create_returns_true_on_success(self):
        """RefreshTokenCache.create returns True when token is stored successfully."""
        from package.app.cache.refresh_token import RefreshTokenCache

        cache = RefreshTokenCache()
        with patch.object(cache, "set", new=AsyncMock()), \
             patch.object(cache, "get", new=AsyncMock(return_value={"user_id": "user-123"})):
            result = await cache.create("user-123", "token-abc")
        assert result is True
