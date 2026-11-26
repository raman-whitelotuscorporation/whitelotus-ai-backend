"""
user/handlers/user_get_single.py
method: get_single
"""
from __future__ import annotations
import logging
from typing import TypedDict

from sqlalchemy import select

from sharedlib.base import BaseHandler
from sharedlib.responses import ServiceResponse
from sharedlib.db.models import User
from package.app.db import get_sync_session
from package.app.handlers._profile import _profile

logger = logging.getLogger(__name__)


class Request(TypedDict):
    user_id: str


class RequestData(TypedDict):
    method: str
    request: Request


class GetSingleHandler(BaseHandler):
    @staticmethod
    def name():
        return "get_single"

    def process(self, data: RequestData, corr_id: str):
        request: Request = data.get("request", {})
        if not request:
            return ServiceResponse(400, "Missing request data")

        with get_sync_session() as db:
            user = db.execute(
                select(User).where(User.user_id == request["user_id"])
            ).scalars().first()
            if not user or not user.is_active:
                return ServiceResponse(404, "User not found")
            return ServiceResponse(200, _profile(user))
