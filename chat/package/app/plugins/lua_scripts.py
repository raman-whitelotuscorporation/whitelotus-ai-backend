"""Redis Lua scripts used by agent memory's session CAS and read operations."""
from __future__ import annotations
import redis.asyncio as aioredis
from package.app.settings import settings
from package.app.plugins.base import ToolCategory

# Lua scripts as strings
_SCRIPTS = {
    # Session state CAS: only update if version matches
    "session_cas": """
    local key = KEYS[1]
    local expected_version = tonumber(ARGV[1])
    local new_value = ARGV[2]
    local new_version = tonumber(ARGV[3])
    local ttl = tonumber(ARGV[4])
    
    local current = redis.call('GET', key)
    if current == false then
        -- Key doesn't exist, create with version 1
        redis.call('SETEX', key, ttl, new_version .. '|' .. new_value)
        return {1, new_version}
    end
    
    local version_str, value = string.match(current, '^(%d+)|(.*)$')
    local current_version = tonumber(version_str)
    
    if current_version ~= expected_version then
        -- Version mismatch, return current state
        return {0, current_version, value}
    end
    
    -- Version matches, update atomically
    redis.call('SETEX', key, ttl, new_version .. '|' .. new_value)
    return {1, new_version}
    """,

    # Session state get with version
    "session_get": """
    local key = KEYS[1]
    local current = redis.call('GET', key)
    if current == false then
        return {0, nil}
    end
    local version_str, value = string.match(current, '^(%d+)|(.*)$')
    return {1, tonumber(version_str), value}
    """,


}


class LuaScriptManager:
    """Manages registration and execution of Lua scripts."""
    
    def __init__(self, redis_url: str | None = None):
        self._redis_url = redis_url or settings.REDIS_URL
        self._client: aioredis.Redis | None = None
        self._script_shas: dict[str, str] = {}
        self._loaded = False
    
    async def _get_client(self) -> aioredis.Redis:
        if self._client is None:
            self._client = aioredis.from_url(self._redis_url, decode_responses=True)
        return self._client
    
    async def load_scripts(self) -> None:
        """Load all Lua scripts into Redis and cache their SHAs."""
        client = await self._get_client()
        for name, script in _SCRIPTS.items():
            sha = await client.script_load(script)
            self._script_shas[name] = sha
        self._loaded = True
    
    async def _ensure_loaded(self) -> None:
        if not self._loaded:
            await self.load_scripts()
    
    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None
            self._loaded = False
    
    # High-level operations
    
    async def session_cas(
        self,
        session_id: str,
        tenant_id: str,
        expected_version: int,
        new_value: str,
        new_version: int,
        ttl: int = 3600,
        user_id: str = "_legacy",
    ) -> tuple[bool, int, str | None]:
        """
        Compare-and-swap session state.
        Returns (success, current_version, current_value_if_failed).
        """
        await self._ensure_loaded()
        client = await self._get_client()
        safe_tenant = str(tenant_id or "default")[:64]
        safe_user = str(user_id or "_legacy")[:64]
        safe_session = str(session_id or "")[:64]
        key = f"agent:session:{safe_tenant}:{safe_user}:{safe_session}"
        result = await client.evalsha(
            self._script_shas["session_cas"],
            1, key,
            str(expected_version), new_value, str(new_version), str(ttl),
        )
        if result[0] == 1:
            return True, result[1], None
        return False, result[1], result[2] if len(result) > 2 else None
    
    async def session_get(self, session_id: str, tenant_id: str, user_id: str = "_legacy") -> tuple[int | None, str | None]:
        """Get session state scoped by tenant, user and session."""
        await self._ensure_loaded()
        client = await self._get_client()
        key = f"agent:session:{str(tenant_id or 'default')[:64]}:{str(user_id or '_legacy')[:64]}:{str(session_id or '')[:64]}"
        result = await client.evalsha(self._script_shas["session_get"], 1, key)
        if result[0] == 1:
            return result[1], result[2]
        return None, None
    

# Global instance
_lua_manager: LuaScriptManager | None = None


async def get_lua_manager() -> LuaScriptManager:
    """Get or create the global Lua script manager."""
    global _lua_manager
    if _lua_manager is None:
        _lua_manager = LuaScriptManager()
        await _lua_manager.load_scripts()
    return _lua_manager


async def close_lua_manager() -> None:
    """Close the global Lua script manager."""
    global _lua_manager
    if _lua_manager:
        await _lua_manager.close()
        _lua_manager = None