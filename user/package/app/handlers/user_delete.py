"""
user/handlers/user_delete.py
method: user_delete
"""
from __future__ import annotations
import logging
from datetime import datetime, timezone

from sqlalchemy import select, func, delete

from sharedlib.base import BaseHandler
from sharedlib.responses import ServiceResponse
from sharedlib.db.models import User, Organization, OrganizationMembership, UserMemory, UserMemorySetting, ConversationSummary
from package.app.db import get_sync_session
from package.app.handlers._query import scope_user_query

logger = logging.getLogger(__name__)


class UserDeleteHandler(BaseHandler):
    @staticmethod
    def name():
        return "user_delete"

    def process(self, data: dict, corr_id: str):
        request = data.get("request", {})
        if not request:
            return ServiceResponse(400, "Missing request data")

        with get_sync_session() as db:
            user = db.execute(scope_user_query(
                select(User).where(User.user_id == request["user_id"]), request
            )).scalars().first()
            if not user:
                return ServiceResponse(404, "User not found")
            organization = db.execute(select(Organization).where(
                Organization.tenant_id == user.tenant_id
            ).with_for_update()).scalars().first()
            actor_id = str(request.get("actor_user_id") or "").strip()
            actor_membership = db.execute(select(OrganizationMembership).where(
                OrganizationMembership.tenant_id == user.tenant_id,
                OrganizationMembership.user_id == actor_id,
                OrganizationMembership.is_active.is_(True),
            )).scalars().first() if actor_id else None
            if not organization or not actor_membership or actor_membership.role != "ADMIN":
                return ServiceResponse(403, "Organization administrator permission required")
            if actor_id == user.user_id:
                return ServiceResponse(409, "You cannot deactivate your own workspace account")
            user = db.execute(scope_user_query(
                select(User).where(User.user_id == request["user_id"]).with_for_update(), request
            )).scalars().first()
            if not user:
                return ServiceResponse(404, "User not found")
            membership = db.execute(select(OrganizationMembership).where(
                OrganizationMembership.tenant_id == user.tenant_id,
                OrganizationMembership.user_id == user.user_id,
                OrganizationMembership.is_active.is_(True),
            )).scalars().first()
            if organization and organization.owner_user_id == user.user_id:
                return ServiceResponse(409, "The workspace owner cannot be deactivated")
            if membership and membership.role == "ADMIN":
                admin_count = db.execute(select(func.count(OrganizationMembership.id)).where(
                    OrganizationMembership.tenant_id == user.tenant_id,
                    OrganizationMembership.role == "ADMIN",
                    OrganizationMembership.is_active.is_(True),
                )).scalar_one()
                if int(admin_count) <= 1:
                    return ServiceResponse(409, "The workspace must retain at least one administrator")
            if membership:
                membership.is_active = False
                membership.updated_at = datetime.now(timezone.utc)
            user.is_active = False
            user.auth_version = int(getattr(user, "auth_version", 0) or 0) + 1
            user.updated_at = datetime.now(timezone.utc)
            db.add(user)
            # Deactivation is the account-removal path in this service. Remove
            # personal memories and per-session snapshots from the deactivated
            # account rather than leaving them available for future reactivation.
            db.execute(delete(UserMemory).where(
                UserMemory.tenant_id == user.tenant_id, UserMemory.user_id == user.user_id,
            ))
            db.execute(delete(UserMemorySetting).where(
                UserMemorySetting.tenant_id == user.tenant_id, UserMemorySetting.user_id == user.user_id,
            ))
            db.execute(delete(ConversationSummary).where(
                ConversationSummary.tenant_id == user.tenant_id, ConversationSummary.user_id == user.user_id,
            ))
            db.commit()
            logger.info("User deactivated: %s", user.email)
            return ServiceResponse(204, "User deactivated")
