"""
user/handlers/oauth_token_handler.py
methods: oauth_token_upsert, oauth_token_get_raw
"""
from __future__ import annotations
import logging
from datetime import datetime, timezone
from typing import TypedDict

from sqlalchemy import select

from sharedlib.base import BaseHandler
from sharedlib.responses import ServiceResponse
from sharedlib.db.models import OAuthToken, User
from package.app.db import get_sync_session
from package.app.crypto import encrypt, decrypt

logger = logging.getLogger(__name__)


class UpsertRequest(TypedDict):
    user_id: str
    provider: str
    access_token: str | None
    refresh_token: str | None
    expires_at: str | None
    scopes: str | None
    tenant_id: str | None


class OAuthTokenUpsertHandler(BaseHandler):
    @staticmethod
    def name():
        return "oauth_token_upsert"

    def process(self, data: dict, corr_id: str):
        req: UpsertRequest = data.get("request", {})
        user_id  = req.get("user_id", "")
        provider = req.get("provider", "")
        if not user_id or not provider:
            return ServiceResponse(400, "user_id and provider required")

        now = datetime.now(timezone.utc)
        expires_dt = None
        if req.get("expires_at"):
            try:
                expires_dt = datetime.fromisoformat(req["expires_at"])
            except ValueError:
                return ServiceResponse(400, "expires_at must be ISO-8601")

        with get_sync_session() as db:
            owner_tenant = db.execute(select(User.tenant_id).where(User.user_id == user_id)).scalar_one_or_none()
            if not owner_tenant:
                return ServiceResponse(404, "User not found")
            tenant_id = str(owner_tenant)[:64]
            if req.get("tenant_id") and str(req["tenant_id"])[:64] != tenant_id:
                return ServiceResponse(403, "Tenant mismatch")
            row = db.execute(
                select(OAuthToken).where(
                    OAuthToken.tenant_id == tenant_id,
                    OAuthToken.user_id == user_id,
                    OAuthToken.provider == provider,
                )
            ).scalars().first()

            if row is None:
                row = OAuthToken(tenant_id=tenant_id, user_id=user_id, provider=provider, created_at=now, updated_at=now)
                db.add(row)

            if req.get("access_token") is not None:
                row.access_token_enc = encrypt(req["access_token"]) if req["access_token"] else None
            if req.get("refresh_token") is not None:
                row.refresh_token_enc = encrypt(req["refresh_token"]) if req["refresh_token"] else None
            if expires_dt is not None:
                row.expires_at = expires_dt
            if req.get("scopes") is not None:
                row.scopes = req["scopes"]
            row.updated_at = now

            db.commit()
            logger.info("oauth_token_upsert user=%s provider=%s", user_id, provider)
            return ServiceResponse(200, {"provider": provider, "user_id": user_id})


class OAuthTokenGetRawHandler(BaseHandler):
    @staticmethod
    def name():
        return "oauth_token_get_raw"

    def process(self, data: dict, corr_id: str):
        req = data.get("request", {})
        user_id  = req.get("user_id", "")
        provider = req.get("provider", "")
        if not user_id or not provider:
            return ServiceResponse(400, "user_id and provider required")

        with get_sync_session() as db:
            owner_tenant = db.execute(select(User.tenant_id).where(User.user_id == user_id)).scalar_one_or_none()
            if not owner_tenant:
                return ServiceResponse(404, "Token not found")
            tenant_id = str(owner_tenant)[:64]
            if req.get("tenant_id") and str(req["tenant_id"])[:64] != tenant_id:
                return ServiceResponse(403, "Tenant mismatch")
            row = db.execute(
                select(OAuthToken).where(
                    OAuthToken.tenant_id == tenant_id,
                    OAuthToken.user_id == user_id,
                    OAuthToken.provider == provider,
                )
            ).scalars().first()

            if not row:
                return ServiceResponse(404, "Token not found")

            return ServiceResponse(200, {
                "provider":      row.provider,
                "access_token":  decrypt(row.access_token_enc) if row.access_token_enc else None,
                "refresh_token": decrypt(row.refresh_token_enc) if row.refresh_token_enc else None,
                "expires_at":    row.expires_at.isoformat() if row.expires_at else None,
                "scopes":        row.scopes,
            })
