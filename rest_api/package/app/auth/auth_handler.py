"""
auth_handler.py — JWT sign, decode, and token lifecycle.
Mirrors reference AuthHandler pattern:
  - sign_token(type, **payload)
  - make_tokens(user_id, role) → {access_token, refresh_token, token_type}
  - decode_access / decode_refresh
  - delete_refresh_token / delete_all_refresh_tokens
"""
from __future__ import annotations
import logging
import time

import jwt
from jwt.exceptions import InvalidTokenError, ExpiredSignatureError  # noqa: F401

from package.app.settings import settings
from package.app.cache.refresh_token import RefreshTokenCache

logger = logging.getLogger(__name__)


class AuthHandler:
    _SECRET    = settings.JWT_SECRET_KEY
    _ALGORITHM = settings.JWT_ALGORITHM
    _ACCESS_EXPIRE  = settings.ACCESS_TOKEN_EXPIRE_MINUTES   # minutes
    _REFRESH_EXPIRE = settings.REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60  # minutes

    # ── Token creation ────────────────────────────────────────────────────────

    @classmethod
    def sign_token(cls, kind: str, **kwargs) -> str:
        """Base token signer — mirrors reference sign_token(token_type, **kwargs)."""
        expire_minutes = cls._ACCESS_EXPIRE if kind == "access" else cls._REFRESH_EXPIRE
        payload = {
            "exp": time.time() + 60 * expire_minutes,
            "kind": kind,
            **kwargs,
        }
        return jwt.encode(payload, cls._SECRET, algorithm=cls._ALGORITHM)

    @classmethod
    def create_access_token(
        cls,
        user_id: str,
        role: str,
        tenant_id: str | None = None,
        timezone_name: str | None = None,
        timezone_source: str = "unknown",
        timezone_confirmed: bool = False,
        auth_version: int = 0,
    ) -> str:
        return cls.sign_token(
            "access",
            sub=user_id,
            role=role,
            tenant_id=(tenant_id or settings.DEFAULT_TENANT_ID),
            timezone=(timezone_name or "UTC"),
            timezone_source=(timezone_source or "unknown"),
            timezone_confirmed=bool(timezone_confirmed),
            auth_version=int(auth_version or 0),
        )

    @classmethod
    async def create_refresh_token(cls, user_id: str, auth_version: int = 0) -> str:
        token = cls.sign_token(
            "refresh",
            sub=user_id,
            auth_version=int(auth_version or 0),
        )
        stored = await RefreshTokenCache().create(user_id, token)
        if not stored:
            raise RuntimeError(
                "Session storage is temporarily unavailable. "
                "Please try again in a moment."
            )
        return token

    @classmethod
    async def make_tokens(
        cls,
        user_id: str,
        role: str,
        tenant_id: str | None = None,
        timezone_name: str | None = None,
        timezone_source: str = "unknown",
        timezone_confirmed: bool = False,
        auth_version: int = 0,
    ) -> dict:
        """
        Mirrors reference make_auth_tokens — returns dict with
        access_token, refresh_token, token_type.
        """
        return {
            "access_token":  cls.create_access_token(
                user_id, role, tenant_id, timezone_name,
                timezone_source, timezone_confirmed, auth_version,
            ),
            "refresh_token": await cls.create_refresh_token(user_id, auth_version),
            "token_type":    "bearer",
        }

    # ── Token decode ──────────────────────────────────────────────────────────

    @classmethod
    def decode_token(cls, token: str) -> dict | None:
        try:
            return jwt.decode(token, cls._SECRET, algorithms=[cls._ALGORITHM])
        except jwt.ExpiredSignatureError:
            pass  # expected — frontend will use refresh token
        except InvalidTokenError as e:
            logger.warning("JWT decode failed: %s", e)
        return None

    @classmethod
    def decode_access(cls, token: str) -> dict | None:
        payload = cls.decode_token(token)
        if payload and payload.get("kind") == "access":
            return payload
        return None

    @classmethod
    def decode_refresh(cls, token: str) -> dict | None:
        payload = cls.decode_token(token)
        if payload and payload.get("kind") == "refresh":
            return payload
        return None

    @classmethod
    async def validate_current_user(cls, payload: dict) -> dict | None:
        """Resolve the JWT subject through the authoritative user service.

        Missing/deactivated users and stale authorization versions are rejected.
        Service failures raise so the gateway can fail closed rather than trust
        potentially stale authorization claims.
        """
        user_id = str(payload.get("sub") or "").strip()
        if not user_id:
            return None

        # The gateway and user service share the application's PostgreSQL database.
        # Read only authorization fields here instead of opening a new RabbitMQ RPC
        # connection on every proxied request.
        from sqlalchemy import select
        from sharedlib.db.database import AsyncSessionLocal
        from sharedlib.db.models import User

        async with AsyncSessionLocal() as db:
            result = await db.execute(
                select(
                    User.role,
                    User.is_active,
                    User.auth_version,
                    User.tenant_id,
                    User.timezone,
                    User.timezone_source,
                    User.timezone_confirmed,
                ).where(User.user_id == user_id)
            )
            row = result.first()
        if row is None:
            return None
        user = {
            "role": row.role.value if hasattr(row.role, "value") else row.role,
            "is_active": row.is_active,
            "auth_version": row.auth_version,
            "tenant_id": row.tenant_id,
            "timezone": row.timezone,
            "timezone_source": row.timezone_source,
            "timezone_confirmed": row.timezone_confirmed,
        }
        if not bool(user.get("is_active", False)):
            return None
        try:
            token_version = int(payload.get("auth_version", 0) or 0)
            current_version = int(user.get("auth_version", 0) or 0)
        except (TypeError, ValueError):
            return None
        if token_version != current_version:
            return None

        current_role = str(user.get("role", "MEMBER"))
        token_role = str(payload.get("role", "MEMBER"))
        current_tenant = str(user.get("tenant_id") or settings.DEFAULT_TENANT_ID)
        token_tenant = str(payload.get("tenant_id") or settings.DEFAULT_TENANT_ID)
        # This also invalidates legacy access tokens issued before auth_version
        # was introduced, including tokens whose role/tenant was changed earlier.
        if token_role != current_role or token_tenant != current_tenant:
            return None

        current = dict(payload)
        current["role"] = user.get("role", "MEMBER")
        current["tenant_id"] = user.get("tenant_id") or settings.DEFAULT_TENANT_ID
        current["timezone"] = user.get("timezone") or "UTC"
        current["timezone_source"] = user.get("timezone_source") or "unknown"
        current["timezone_confirmed"] = bool(user.get("timezone_confirmed", False))
        current["auth_version"] = current_version
        return current

    # ── Refresh token lifecycle ───────────────────────────────────────────────

    @classmethod
    async def delete_refresh_token(cls, user_id: str, token: str) -> None:
        await RefreshTokenCache().delete_token(user_id, token)

    @classmethod
    async def delete_all_refresh_tokens(cls, user_id: str) -> None:
        await RefreshTokenCache().delete_user(user_id)
