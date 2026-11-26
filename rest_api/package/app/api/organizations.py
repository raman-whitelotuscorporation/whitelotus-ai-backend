"""Tenant-scoped organization and membership API."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import EmailStr, Field

from package.app.api.call_service import acall_service
from package.app.auth.auth_bearer import JWTBearer
from package.app.schemas.common import BaseModel, BaseResponseSchema
from package.app.settings import settings


class CreateInvitationSchema(BaseModel):
    email: EmailStr
    role: Literal["MEMBER"] = "MEMBER"


class UpdateMemberRoleSchema(BaseModel):
    role: Literal["ADMIN", "MEMBER"]


organization_router = APIRouter(
    prefix="/organizations",
    tags=["organizations"],
    dependencies=[Depends(JWTBearer())],
)


def _identity(request: Request) -> dict:
    credentials = getattr(request.state, "credentials", {}) or {}
    return {
        "tenant_id": str(credentials.get("tenant_id") or "").strip(),
        "user_id": str(credentials.get("sub") or "").strip(),
        "role": str(credentials.get("role") or "MEMBER").upper(),
    }


def _is_admin(request: Request) -> bool:
    return _identity(request)["role"] == "ADMIN"


def _error(data: dict, response: Response):
    response.status_code = int(data.get("code", 500))
    payload = data.get("response")
    if isinstance(payload, dict):
        return payload
    return {"message": str(payload or "Organization request failed")}


@organization_router.get("/me")
async def get_organization(request: Request, response: Response):
    identity = _identity(request)
    data = await acall_service(
        request_data={"method": "organization_get", "request": identity},
        destination=settings.EXCHANGE_USER,
        source=settings.EXCHANGE_REST_API,
    )
    if data["code"] != 200:
        return _error(data, response)
    return data["response"]


@organization_router.get("/members")
async def list_members(request: Request, response: Response):
    identity = _identity(request)
    data = await acall_service(
        request_data={"method": "organization_members_list", "request": identity},
        destination=settings.EXCHANGE_USER,
        source=settings.EXCHANGE_REST_API,
    )
    if data["code"] != 200:
        return _error(data, response)
    return data["response"]


@organization_router.get("/invitations")
async def list_invitations(request: Request, response: Response):
    if not _is_admin(request):
        response.status_code = 403
        return {"message": "Organization administrator permission required."}
    identity = _identity(request)
    data = await acall_service(
        request_data={"method": "organization_invitations_list", "request": identity},
        destination=settings.EXCHANGE_USER,
        source=settings.EXCHANGE_REST_API,
    )
    if data["code"] != 200:
        return _error(data, response)
    return data["response"]


@organization_router.post("/invitations", status_code=201)
async def create_invitation(
    req: CreateInvitationSchema,
    request: Request,
    response: Response,
):
    if not _is_admin(request):
        response.status_code = 403
        return {"message": "Organization administrator permission required."}
    identity = _identity(request)
    data = await acall_service(
        request_data={
            "method": "organization_invite",
            "request": {**identity, "email": str(req.email).lower(), "role": req.role},
        },
        destination=settings.EXCHANGE_USER,
        source=settings.EXCHANGE_REST_API,
    )
    if data["code"] != 201:
        return _error(data, response)
    return data["response"]


@organization_router.post("/invitations/{invitation_id}/reissue")
async def reissue_invitation(invitation_id: int, request: Request, response: Response):
    if not _is_admin(request):
        response.status_code = 403
        return {"message": "Organization administrator permission required."}
    identity = _identity(request)
    data = await acall_service(
        request_data={
            "method": "organization_invitation_reissue",
            "request": {**identity, "invitation_id": invitation_id},
        },
        destination=settings.EXCHANGE_USER,
        source=settings.EXCHANGE_REST_API,
    )
    if data["code"] != 200:
        return _error(data, response)
    return data["response"]


@organization_router.put("/members/{user_id}/role")
async def update_member_role(
    user_id: str,
    req: UpdateMemberRoleSchema,
    request: Request,
    response: Response,
):
    if not _is_admin(request):
        response.status_code = 403
        return {"message": "Organization administrator permission required."}
    identity = _identity(request)
    data = await acall_service(
        request_data={
            "method": "organization_member_role_update",
            "request": {
                "tenant_id": identity["tenant_id"],
                "actor_user_id": identity["user_id"],
                "user_id": user_id,
                "role": req.role,
            },
        },
        destination=settings.EXCHANGE_USER,
        source=settings.EXCHANGE_REST_API,
    )
    if data["code"] != 200:
        return _error(data, response)
    return data["response"]


@organization_router.delete("/members/{user_id}")
async def remove_member(user_id: str, request: Request, response: Response):
    if not _is_admin(request):
        response.status_code = 403
        return {"message": "Organization administrator permission required."}
    identity = _identity(request)
    data = await acall_service(
        request_data={
            "method": "organization_member_remove",
            "request": {
                "tenant_id": identity["tenant_id"],
                "actor_user_id": identity["user_id"],
                "user_id": user_id,
            },
        },
        destination=settings.EXCHANGE_USER,
        source=settings.EXCHANGE_REST_API,
    )
    response.status_code = int(data["code"])
    if data["code"] == 204:
        return Response(status_code=204)
    return _error(data, response)
