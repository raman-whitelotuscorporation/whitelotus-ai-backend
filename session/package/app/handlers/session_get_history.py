"""
session/handlers/session_get_history.py
method: history_get
"""
from __future__ import annotations

import logging
from typing import TypedDict, Optional

from sqlalchemy import select

from sharedlib.base import BaseHandler
from sharedlib.responses import ServiceResponse
from sharedlib.db.models import ChatSession, ChatMessage
from sharedlib.chat.messages import decode_message
from package.app.db import get_sync_session

logger = logging.getLogger(__name__)


class Request(TypedDict):
    session_id: str
    user_id: Optional[str]


class RequestData(TypedDict):
    method: str
    request: Request


class HistoryGetHandler(BaseHandler):
    @staticmethod
    def name():
        return "history_get"

    def process(self, data: RequestData, corr_id: str):
        request: Request = data.get("request", {})
        if not request or not request.get("session_id") or not request.get("user_id"):
            return ServiceResponse(400, "Missing request data")

        with get_sync_session() as db:
            session = db.execute(
                select(ChatSession).where(
                    ChatSession.session_id == request["session_id"],
                    ChatSession.tenant_id == (request.get("tenant_id") or "default"),
                )
            ).scalars().first()
            if not session:
                return ServiceResponse(404, "Session not found")

            # Fail closed. A session without an owner is not readable through the
            # authenticated history endpoint.
            if not session.user_id or session.user_id != request["user_id"]:
                return ServiceResponse(403, "Forbidden")

            messages = db.execute(
                select(ChatMessage)
                .join(ChatSession, ChatSession.session_id == ChatMessage.session_id)
                .where(
                    ChatMessage.session_id == request["session_id"],
                    ChatSession.tenant_id == (request.get("tenant_id") or "default"),
                    ChatSession.user_id == request["user_id"],
                )
                .order_by(ChatMessage.created_at, ChatMessage.id)
            ).scalars().all()

            normalized: list[dict] = []
            for message in messages:
                decoded = decode_message(message.content, role=message.role)
                if decoded is None:
                    continue
                normalized.append({
                    "role": decoded["role"],
                    "type": decoded.get("type", "text"),
                    "content": decoded.get("content", ""),
                    "data": decoded.get("data", {}),
                    "created_at": message.created_at.isoformat() if message.created_at else None,
                })

            return ServiceResponse(200, {
                "session_id": request["session_id"],
                "messages": normalized,
            })
