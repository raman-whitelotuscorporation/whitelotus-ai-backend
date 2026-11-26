"""
session/handlers/session_get_all.py
method: session_get_all
"""
from __future__ import annotations
import logging

from sqlalchemy import select

from sharedlib.base import BaseHandler
from sharedlib.responses import ServiceResponse
from sharedlib.db.models import ChatSession
from package.app.db import get_sync_session

logger = logging.getLogger(__name__)


class SessionGetAllHandler(BaseHandler):
    @staticmethod
    def name():
        return "session_get_all"

    def process(self, data: dict, corr_id: str):
        request = data.get("request", {})
        user_id = str(request.get("user_id") or "")
        tenant_id = str(request.get("tenant_id") or "default")[:64]
        if not user_id:
            # Never turn a malformed internal request into a tenant-wide listing.
            return ServiceResponse(400, "Missing request data")

        with get_sync_session() as db:
            query = select(ChatSession).where(
                ChatSession.tenant_id == tenant_id,
                ChatSession.user_id == user_id,
            ).order_by(ChatSession.updated_at.desc())
            sessions = db.execute(query).scalars().all()
            return ServiceResponse(200, [
                {
                    "session_id": s.session_id,
                    "title": s.title or "New chat",
                    "created_at": s.created_at.isoformat() if s.created_at else None,
                    "updated_at": s.updated_at.isoformat() if s.updated_at else None,
                }
                for s in sessions
            ])
