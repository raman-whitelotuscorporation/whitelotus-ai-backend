"""
user/handlers/user_login.py
method: login
"""
from __future__ import annotations
import logging
from typing import TypedDict

from sqlalchemy import select

from sharedlib.base import BaseHandler
from sharedlib.responses import ServiceResponse
from sharedlib.db.models import User
from package.app.security import verify_password
from package.app.db import get_sync_session
from package.app.handlers._profile import _profile

logger = logging.getLogger(__name__)


class Request(TypedDict):
    email: str
    password: str


class RequestData(TypedDict):
    method: str
    request: Request


class LoginHandler(BaseHandler):
    @staticmethod
    def name():
        return "login"

    def process(self, data: RequestData, corr_id: str):
        request: Request = data.get("request", {})
        if not request:
            return ServiceResponse(400, "Missing request data")

        with get_sync_session() as db:
            user = db.execute(
                select(User).where(User.email == request["email"].lower().strip())
            ).scalars().first()
            if not user or not verify_password(request["password"], user.hashed_password):
                return ServiceResponse(401, "Invalid email or password")
            if not user.is_active:
                return ServiceResponse(403, "Account is deactivated")
            logger.info("User login: %s", user.email)
            return ServiceResponse(200, _profile(user))
