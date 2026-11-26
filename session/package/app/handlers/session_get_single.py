"""
session/handlers/session_get_single.py
method: session_get_single
"""
from __future__ import annotations
import logging
from typing import TypedDict, Optional

from sqlalchemy import select

from sharedlib.base import BaseHandler
from sharedlib.responses import ServiceResponse
from sharedlib.db.models import ChatSession
from package.app.db import get_sync_session

logger = logging.getLogger(__name__)


class Request(TypedDict):
    session_id: str
    user_id: Optional[str]


class RequestData(TypedDict):
    method: str
    request: Request


class SessionGetSingleHandler(BaseHandler):
    @staticmethod
    def name():
        return "session_get_single"

    def process(self, data: RequestData, corr_id: str):
        request: Request = data.get("request", {})
        if not request:
            return ServiceResponse(400, "Missing request data")

        with get_sync_session() as db:
            tenant_id = str(request.get("tenant_id") or "default")[:64]
            user_id = str(request.get("user_id") or "")
            session = db.execute(
                select(ChatSession).where(
                    ChatSession.session_id == request.get("session_id"),
                    ChatSession.tenant_id == tenant_id,
                    ChatSession.user_id == user_id,
                )
            ).scalars().first()
            if not session:
                # Preserve the existing 403/404 distinction without returning data.
                same_tenant = db.execute(
                    select(ChatSession.session_id).where(
                        ChatSession.session_id == request.get("session_id"),
                        ChatSession.tenant_id == tenant_id,
                    )
                ).scalar_one_or_none()
                if same_tenant is not None:
                    return ServiceResponse(403, "Forbidden")
                return ServiceResponse(404, "Session not found")
            return ServiceResponse(200, {
                "session_id": session.session_id,
                "title": session.title or "New chat",
                "created_at": session.created_at.isoformat() if session.created_at else None,
                "updated_at": session.updated_at.isoformat() if session.updated_at else None,
            })
