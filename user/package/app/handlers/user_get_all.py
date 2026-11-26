"""
user/handlers/user_get_all.py
method: get_all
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
from package.app.handlers._query import scope_user_query

logger = logging.getLogger(__name__)


class RequestData(TypedDict):
    method: str
    request: dict


class GetAllHandler(BaseHandler):
    @staticmethod
    def name():
        return "get_all"

    def process(self, data: dict, corr_id: str):
        request = data.get("request", {}) or {}
        with get_sync_session() as db:
            statement = scope_user_query(
                select(User).order_by(User.created_at.desc()), request
            )
            result = db.execute(statement)
            return ServiceResponse(200, [_profile(u) for u in result.scalars().all()])
