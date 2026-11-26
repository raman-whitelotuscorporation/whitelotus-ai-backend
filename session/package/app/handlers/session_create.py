"""
session/handlers/session_create.py
method: session_create
"""
from __future__ import annotations
import uuid
import logging
from typing import TypedDict, Optional

from sharedlib.base import BaseHandler
from sharedlib.responses import ServiceResponse
from sharedlib.db.models import ChatSession
from package.app.db import get_sync_session

logger = logging.getLogger(__name__)


class Request(TypedDict):
    user_id: Optional[str]


class RequestData(TypedDict):
    method: str
    request: Request


class SessionCreateHandler(BaseHandler):
    @staticmethod
    def name():
        return "session_create"

    def process(self, data: RequestData, corr_id: str):
        request: Request = data.get("request", {})
        user_id = str(request.get("user_id") or "")
        if not user_id:
            return ServiceResponse(400, "Missing request data")
        tenant_id = str(request.get("tenant_id") or "default")[:64]
        session_id = str(uuid.uuid4())
        with get_sync_session() as db:
            db.add(ChatSession(
                session_id=session_id,
                user_id=user_id,
                tenant_id=tenant_id,
                title="New chat",
            ))
            db.commit()
        logger.info("Session created: %s user=%s", session_id, user_id)
        return ServiceResponse(201, {"session_id": session_id})
