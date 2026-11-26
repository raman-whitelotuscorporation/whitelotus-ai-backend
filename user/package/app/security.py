"""
Security utilities — password hashing and JWT token creation/verification.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Literal

import bcrypt
from jose import JWTError, jwt

from package.app.settings import settings


# ── Password ──────────────────────────────────────────────────────────────────

def hash_password(plain: str) -> str:
    return bcrypt.hashpw(plain.encode(), bcrypt.gensalt()).decode()


def verify_password(plain: str, hashed: str) -> bool:
    return bcrypt.checkpw(plain.encode(), hashed.encode())


# ── JWT ───────────────────────────────────────────────────────────────────────

def _create_token(
    subject: str,
    kind: Literal["access", "refresh"],
    extra: dict | None = None,
) -> str:
    if kind == "access":
        expire = datetime.now(timezone.utc) + timedelta(
            minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES
        )
    else:
        expire = datetime.now(timezone.utc) + timedelta(
            days=settings.REFRESH_TOKEN_EXPIRE_DAYS
        )

    payload: dict = {"sub": subject, "kind": kind, "exp": expire}
    if extra:
        payload.update(extra)

    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def create_access_token(user_id: str, role: str) -> str:
    return _create_token(user_id, "access", {"role": role})


def create_refresh_token(user_id: str) -> str:
    return _create_token(user_id, "refresh")


def decode_token(token: str) -> dict:
    """
    Decode and validate a JWT. Raises JWTError on any failure.
    Returns the full payload dict.
    """
    return jwt.decode(
        token,
        settings.JWT_SECRET_KEY,
        algorithms=[settings.JWT_ALGORITHM],
    )


def decode_access_token(token: str) -> dict:
    payload = decode_token(token)
    if payload.get("kind") != "access":
        raise JWTError("Not an access token")
    return payload


def decode_refresh_token(token: str) -> dict:
    payload = decode_token(token)
    if payload.get("kind") != "refresh":
        raise JWTError("Not a refresh token")
    return payload
