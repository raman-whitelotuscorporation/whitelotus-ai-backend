"""
user/handlers/user_update.py
methods: update, change_password, verify_email, reset_password, update_role
"""
from __future__ import annotations
import logging
from datetime import datetime, timezone
from typing import TypedDict, Optional

from sqlalchemy import select, func

from sharedlib.base import BaseHandler
from sharedlib.responses import ServiceResponse
from sharedlib.db.models import User, Organization, OrganizationMembership
from sharedlib.enum.role import UserRole
from package.app.security import hash_password, verify_password
from package.app.db import get_sync_session
from package.app.handlers._profile import _profile
from package.app.handlers._query import scope_user_query
from sharedlib.timezones import validate_timezone

logger = logging.getLogger(__name__)


class UpdateHandler(BaseHandler):
    @staticmethod
    def name():
        return "update"

    def process(self, data: dict, corr_id: str):
        request = data.get("request", {})
        if not request:
            return ServiceResponse(400, "Missing request data")

        with get_sync_session() as db:
            user = db.execute(scope_user_query(
                select(User).where(User.user_id == request["user_id"]), request
            )).scalars().first()
            if not user or not user.is_active:
                return ServiceResponse(404, "User not found")
            if request.get("display_name") is not None:
                user.display_name = request["display_name"].strip()
            if request.get("avatar_url") is not None:
                user.avatar_url = request["avatar_url"].strip() or None
            if request.get("timezone") is not None:
                timezone_name = str(request["timezone"]).strip()
                try:
                    user.timezone = validate_timezone(timezone_name)
                except ValueError:
                    return ServiceResponse(400, "Invalid timezone")
                user.timezone_source = "profile"
                user.timezone_confirmed = True
            user.updated_at = datetime.now(timezone.utc)
            db.add(user)
            db.commit()
            db.refresh(user)
            return ServiceResponse(200, _profile(user))


class ChangePasswordHandler(BaseHandler):
    @staticmethod
    def name():
        return "change_password"

    def process(self, data: dict, corr_id: str):
        request = data.get("request", {})
        if not request:
            return ServiceResponse(400, "Missing request data")

        with get_sync_session() as db:
            user = db.execute(scope_user_query(
                select(User).where(User.user_id == request["user_id"]), request
            )).scalars().first()
            if not user or not user.is_active:
                return ServiceResponse(404, "User not found")
            if not verify_password(request["current_password"], user.hashed_password):
                return ServiceResponse(400, "Current password is incorrect")
            user.hashed_password = hash_password(request["new_password"])
            user.auth_version = int(getattr(user, "auth_version", 0) or 0) + 1
            user.updated_at = datetime.now(timezone.utc)
            db.add(user)
            db.commit()
            return ServiceResponse(204, "Password changed")


class VerifyEmailHandler(BaseHandler):
    @staticmethod
    def name():
        return "verify_email"

    def process(self, data: dict, corr_id: str):
        request = data.get("request", {})
        if not request:
            return ServiceResponse(400, "Missing request data")

        with get_sync_session() as db:
            user = db.execute(scope_user_query(
                select(User).where(User.user_id == request["user_id"]), request
            )).scalars().first()
            if not user or not user.is_active:
                return ServiceResponse(404, "User not found")
            if hasattr(user, "is_email_verified"):
                user.is_email_verified = True
            user.updated_at = datetime.now(timezone.utc)
            db.add(user)
            db.commit()
            db.refresh(user)
            return ServiceResponse(200, _profile(user))


class ResetPasswordHandler(BaseHandler):
    @staticmethod
    def name():
        return "reset_password"

    def process(self, data: dict, corr_id: str):
        request = data.get("request", {})
        if not request or not request.get("new_password"):
            return ServiceResponse(400, "Missing request data")

        with get_sync_session() as db:
            user = db.execute(scope_user_query(
                select(User).where(User.user_id == request["user_id"]), request
            )).scalars().first()
            if not user or not user.is_active:
                return ServiceResponse(404, "User not found")
            user.hashed_password = hash_password(request["new_password"])
            user.auth_version = int(getattr(user, "auth_version", 0) or 0) + 1
            user.updated_at = datetime.now(timezone.utc)
            db.add(user)
            db.commit()
            db.refresh(user)
            logger.info("Password reset for user_id=%s", request["user_id"])
            return ServiceResponse(200, _profile(user))


class UpdateRoleHandler(BaseHandler):
    @staticmethod
    def name():
        return "update_role"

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
            try:
                new_role = UserRole(request["role"])
            except (ValueError, TypeError):
                return ServiceResponse(400, "Invalid role")
            organization = db.execute(select(Organization).where(
                Organization.tenant_id == user.tenant_id
            ).with_for_update()).scalars().first()
            actor_id = str(request.get("actor_user_id") or "").strip()
            actor_membership = db.execute(select(OrganizationMembership).where(
                OrganizationMembership.tenant_id == user.tenant_id,
                OrganizationMembership.user_id == actor_id,
                OrganizationMembership.is_active.is_(True),
            )).scalars().first() if actor_id else None
            if not organization or not actor_membership or actor_membership.role != UserRole.ADMIN.value:
                return ServiceResponse(403, "Organization administrator permission required")
            # Re-read the target under the organization lock so concurrent role
            # changes/deactivation use a consistent lock order and current state.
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
            if organization and organization.owner_user_id == user.user_id and new_role != UserRole.ADMIN:
                return ServiceResponse(409, "The workspace owner must remain an administrator")
            if membership and membership.role == UserRole.ADMIN.value and new_role != UserRole.ADMIN:
                admin_count = db.execute(select(func.count(OrganizationMembership.id)).where(
                    OrganizationMembership.tenant_id == user.tenant_id,
                    OrganizationMembership.role == UserRole.ADMIN.value,
                    OrganizationMembership.is_active.is_(True),
                )).scalar_one()
                if int(admin_count) <= 1:
                    return ServiceResponse(409, "The workspace must retain at least one administrator")
            user.role = new_role
            if membership:
                membership.role = new_role.value
                membership.updated_at = datetime.now(timezone.utc)
            user.auth_version = int(getattr(user, "auth_version", 0) or 0) + 1
            user.updated_at = datetime.now(timezone.utc)
            db.add(user)
            db.commit()
            db.refresh(user)
            logger.info("Role updated: %s → %s", user.email, request["role"])
            return ServiceResponse(200, _profile(user))


class ByEmailHandler(BaseHandler):
    @staticmethod
    def name():
        return "by_email"

    def process(self, data: dict, corr_id: str):
        request = data.get("request", {})
        if not request:
            return ServiceResponse(400, "Missing request data")

        with get_sync_session() as db:
            user = db.execute(scope_user_query(
                select(User).where(User.email == request["email"].lower().strip()), request
            )).scalars().first()
            if not user:
                return ServiceResponse(404, "User not found")
            return ServiceResponse(200, _profile(user))
