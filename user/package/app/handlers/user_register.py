"""Create a user and either provision a workspace or accept an invitation."""
from __future__ import annotations
import hashlib
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone as dt_timezone
from typing import TypedDict

from sqlalchemy import select

from sharedlib.base import BaseHandler
from sharedlib.responses import ServiceResponse
from sharedlib.db.models import User, Organization, OrganizationMembership, OrganizationInvitation
from sharedlib.enum.role import UserRole
from package.app.security import hash_password
from package.app.db import get_sync_session
from package.app.handlers._profile import _profile
from package.app.settings import settings
from sharedlib.timezones import resolve_timezone

logger = logging.getLogger(__name__)


class Request(TypedDict, total=False):
    email: str
    password: str
    display_name: str
    organization_name: str
    invite_token: str
    timezone: str


class RequestData(TypedDict):
    method: str
    request: Request


def _workspace_slug(name: str, tenant_id: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "workspace"
    return f"{normalized[:130]}-{tenant_id.replace('-', '')[:8]}"


class UserCreateHandler(BaseHandler):
    @staticmethod
    def name():
        return "user_create"

    def process(self, data: RequestData, corr_id: str):
        request: Request = data.get("request", {})
        if not request:
            return ServiceResponse(400, "Missing request data")

        email = str(request.get("email") or "").lower().strip()
        display_name = str(request.get("display_name") or "").strip()
        password = str(request.get("password") or "")
        if not email or not display_name or not password:
            return ServiceResponse(400, "Email, display name, and password are required")
        if len(display_name) < 2 or len(display_name) > 100:
            return ServiceResponse(400, "Display name must contain 2 to 100 characters")

        try:
            timezone_resolution = resolve_timezone(
                requested_timezone=request.get("timezone"),
                default_timezone=getattr(settings, "DEFAULT_USER_TIMEZONE", ""),
            )
        except ValueError:
            return ServiceResponse(500, "Default user timezone configuration is invalid")

        now = datetime.now(dt_timezone.utc)
        invitation_token = str(request.get("invite_token") or "").strip()
        invitation_hash = hashlib.sha256(invitation_token.encode("utf-8")).hexdigest() if invitation_token else ""

        with get_sync_session() as db:
            existing = db.execute(select(User).where(User.email == email)).scalars().first()
            if existing:
                return ServiceResponse(409, "Email already registered")

            organization = None
            invitation = None
            if invitation_hash:
                invitation = db.execute(
                    select(OrganizationInvitation).where(
                        OrganizationInvitation.token_hash == invitation_hash,
                        OrganizationInvitation.email == email,
                        OrganizationInvitation.accepted_at.is_(None),
                        OrganizationInvitation.expires_at > now,
                    ).with_for_update()
                ).scalars().first()
                if not invitation:
                    return ServiceResponse(400, "Invitation is invalid, expired, or already used")
                organization = db.get(Organization, invitation.tenant_id)
                if not organization:
                    return ServiceResponse(400, "Invitation workspace no longer exists")
                try:
                    role = UserRole(invitation.role)
                except ValueError:
                    return ServiceResponse(400, "Invitation has an invalid role")
                if role is not UserRole.MEMBER:
                    return ServiceResponse(400, "Invitation role is not permitted")
                tenant_id = organization.tenant_id
            else:
                tenant_id = str(uuid.uuid4())
                role = UserRole.ADMIN
                org_name = str(request.get("organization_name") or f"{display_name}'s Workspace").strip()
                if not org_name:
                    org_name = f"{display_name}'s Workspace"
                if len(org_name) > 120:
                    return ServiceResponse(400, "Organization name must be 120 characters or fewer")
                organization = Organization(
                    tenant_id=tenant_id,
                    name=org_name,
                    slug=_workspace_slug(org_name, tenant_id),
                    owner_user_id=None,
                    created_at=now,
                    updated_at=now,
                )
                db.add(organization)
                db.flush()

            user_id = str(uuid.uuid4())
            user = User(
                user_id=user_id,
                email=email,
                display_name=display_name,
                hashed_password=hash_password(password),
                role=role,
                is_active=True,
                tenant_id=tenant_id,
                timezone=timezone_resolution.timezone,
                timezone_source=timezone_resolution.source,
                timezone_confirmed=timezone_resolution.confirmed,
            )
            db.add(user)
            db.flush()

            if not invitation:
                organization.owner_user_id = user_id
                organization.updated_at = now

            db.add(OrganizationMembership(
                tenant_id=tenant_id,
                user_id=user_id,
                role=role.value,
                is_active=True,
                joined_at=now,
                updated_at=now,
            ))
            if invitation:
                invitation.accepted_at = now
            db.commit()
            db.refresh(user)
            logger.info("User registered: user_id=%s tenant_id=%s invited=%s", user.user_id, tenant_id, bool(invitation))
            return ServiceResponse(201, _profile(user))
