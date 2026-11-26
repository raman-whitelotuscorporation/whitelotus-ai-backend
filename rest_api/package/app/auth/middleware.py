"""
middleware.py — kept for backward compatibility import only.
JWT auth is now handled by JWTBearer dependency + proxy.py inline check.
"""
from __future__ import annotations

import logging
import os

from fastapi import Request
from fastapi.responses import JSONResponse
from jose import JWTError, jwt
from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger(__name__)

# Routes that do NOT require a JWT
_PUBLIC_PREFIXES: tuple[str, ...] = (
    "/api/user/register",
    "/api/user/login",
    "/api/user/refresh",
    "/api/user/logout",
    "/api/user/ping",
    "/api/health",
    "/api/docs",
    # OAuth start + callback endpoints — browser redirects, no Authorization header
    "/api/integrations/jira/auth",
    "/api/integrations/jira/callback",
    "/api/integrations/slack/auth",
    "/api/integrations/slack/callback",
    "/api/integrations/gmail/auth",
    "/api/integrations/gmail/callback",
    "/api/integrations/google_cal/auth",
    "/api/integrations/google_cal/callback",
    "/api/integrations/google_drive/auth",
    "/api/integrations/google_drive/callback",
    "/api/integrations/teams/auth",
    "/api/integrations/teams/callback",
)

# Routes that must never be reachable via the public gateway.
# The /internal/ endpoints are service-to-service only (direct Docker network calls).
_BLOCKED_PREFIXES: tuple[str, ...] = (
    "/api/user/internal/",
)

_JWT_SECRET = os.getenv("JWT_SECRET_KEY", "change-me-in-production")
_JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")


def _is_public(path: str) -> bool:
    return any(path.startswith(p) for p in _PUBLIC_PREFIXES)


def _is_blocked(path: str) -> bool:
    return any(path.startswith(p) for p in _BLOCKED_PREFIXES)


class JWTAuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        # Always let OPTIONS through — CORS middleware handles preflight
        if request.method == "OPTIONS":
            return await call_next(request)

        # Block internal-only endpoints from public access
        if _is_blocked(request.url.path):
            return JSONResponse(
                status_code=404,
                content={"error": "Not found"},
            )

        if _is_public(request.url.path):
            return await call_next(request)

        # Try Bearer token first, then fall back to HttpOnly cookie
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header.removeprefix("Bearer ").strip()
        else:
            token = request.cookies.get("access_token", "")

        if not token:
            return JSONResponse(
                status_code=401,
                content={"error": "Missing or invalid Authorization header"},
            )
        try:
            payload = jwt.decode(token, _JWT_SECRET, algorithms=[_JWT_ALGORITHM])
        except JWTError as exc:
            logger.warning("JWT validation failed: %s", exc)
            return JSONResponse(
                status_code=401,
                content={"error": "Token is invalid or expired"},
            )

        if payload.get("kind") != "access":
            return JSONResponse(
                status_code=401,
                content={"error": "Refresh token cannot be used for API access"},
            )

        # Inject identity headers — downstream services trust these
        scope = request.scope
        headers = dict(request.headers)
        headers["x-user-id"] = payload.get("sub", "")
        headers["x-user-role"] = payload.get("role", "MEMBER")

        # Rebuild MutableHeaders in scope
        scope["headers"] = [
            (k.lower().encode(), v.encode()) for k, v in headers.items()
        ]

        return await call_next(request)
