"""
session/handlers/session_rename.py
method: session_rename
"""
from __future__ import annotations
import logging
from datetime import datetime, timezone
from typing import TypedDict, Optional

from sqlalchemy import select

from sharedlib.base import BaseHandler
from sharedlib.responses import ServiceResponse
from sharedlib.db.models import ChatSession
from package.app.db import get_sync_session

logger = logging.getLogger(__name__)


class Request(TypedDict):
    session_id: str
    title: str
    user_id: Optional[str]


class SessionRenameHandler(BaseHandler):
    @staticmethod
    def name():
        return "session_rename"

    def process(self, data: dict, corr_id: str):
        request: Request = data.get("request", {})
        if not request or not request.get("session_id") or not request.get("title"):
            return ServiceResponse(400, "Missing session_id or title")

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
            session.title = request["title"][:200]
            session.updated_at = datetime.now(timezone.utc)
            db.commit()
            logger.info("Session renamed: %s -> %r", request["session_id"], request["title"])
            return ServiceResponse(200, {
                "session_id": request["session_id"],
                "title": session.title,
            })
