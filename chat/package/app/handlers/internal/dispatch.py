"""Single safety gate for provider dispatch, shared by graph and internal API."""
from __future__ import annotations

import asyncio
import logging
from typing import TypedDict

from fastapi import Header, Response
from sharedlib.security import constant_time_secret_match

from package.app.settings import settings
from package.app.plugins.tool_result import ToolResult

logger = logging.getLogger(__name__)


class Request(TypedDict):
    tool_name: str
    arguments: dict


class RequestData(TypedDict):
    method: str
    request: Request


def _is_protected_tool(tool_def: object) -> bool:
    category = getattr(getattr(tool_def, "category", None), "value", "")
    return bool(
        getattr(tool_def, "requires_confirmation", False)
        or category in {"WRITE", "DESTRUCTIVE"}
    )


async def dispatch_tool_with_confirmation(
    *,
    user_id: str,
    tenant_id: str,
    session_id: str,
    plugin_name: str,
    tool_name: str,
    arguments: dict,
    action_id: str = "",
    payload_hash: str = "",
    registry: object | None = None,
    redis_client: object | None = None,
) -> ToolResult:
    """Dispatch reads normally; dispatch protected tools only through an approved action.

    This function is the one central provider-dispatch gate. Direct agent execution
    and the internal HTTP endpoint both call it. A caller-supplied ``confirmed``
    boolean is deliberately not accepted as proof of consent.
    """
    if registry is None:
        from package.app.plugins.registry import plugin_registry
        registry = plugin_registry

    if plugin_name:
        plugin, tool_def = registry.find_tool_by_composite(plugin_name, tool_name)
    else:
        plugin, tool_def = registry.find_tool(tool_name)
    if plugin is None or tool_def is None:
        raise ValueError(f"Unknown tool: {plugin_name + '.' if plugin_name else ''}{tool_name}")
    plugin_name = plugin.name

    # A user-level permission override may require confirmation even for a
    # normally read-classified operation. Resolve that live policy here so the
    # execution path and the model-visible capability catalog agree.
    from package.app.plugins.permissions import PermissionResult, permissions
    live_permission = await permissions.check(
        user_id=user_id, plugin_name=plugin_name, tool_name=tool_name,
        tool_category=tool_def.category.value, plugin_connected=True,
        tenant_id=tenant_id,
    )
    if live_permission.result in {PermissionResult.DENY, PermissionResult.NOT_CONNECTED}:
        raise PermissionError(f"You don't have permission to use {tool_name}.")
    requires_approval = (
        _is_protected_tool(tool_def)
        or live_permission.result == PermissionResult.REQUIRES_CONFIRMATION
    )
    if not requires_approval:
        return await registry.dispatch_composite(
            user_id=user_id,
            plugin_name=plugin_name,
            tool_name=tool_name,
            arguments=arguments,
            confirmed=False,
            tenant_id=tenant_id,
        )

    if not all((user_id, tenant_id, session_id, action_id, payload_hash)):
        raise PermissionError(
            f"This action ({plugin_name}.{tool_name}) requires a matching pending approval."
        )

    # Check rate limits before claiming the approved action: a limiter rejection
    # must not consume the user's approval. Writes fail closed if Redis is down.
    from package.app.plugins.ratelimit import rate_limiter
    from package.app.plugins.base import ToolCategory
    effective_limit = int(getattr(tool_def, "rate_limit", 20) or 20)
    if tool_def.category == ToolCategory.READ and settings.INTEGRATION_READ_RATE_LIMIT > 0:
        effective_limit = min(effective_limit, settings.INTEGRATION_READ_RATE_LIMIT)
    await rate_limiter.check(
        user_id=user_id,
        plugin_name=plugin_name,
        tool_name=tool_name,
        limit=effective_limit,
        tenant_id=tenant_id,
        is_write=tool_def.category in {ToolCategory.WRITE, ToolCategory.DESTRUCTIVE},
    )

    # Approval state and execution claims are durable PostgreSQL records. A DB
    # failure still fails closed. Redis remains a separate rate-limit dependency.
    from package.app.agent.confirmation_engine import PendingActionStore
    store = PendingActionStore(None, settings.CONFIRMATION_TTL_SECONDS)
    tool_id = f"{plugin_name}.{tool_name}"
    provider_started = False
    try:
        action = await store.claim_for_execution(
            action_id,
            tenant_id=tenant_id,
            user_id=user_id,
            session_id=session_id,
            tool_id=tool_id,
            args=arguments,
            payload_hash=payload_hash,
        )
        if action is None:
            # A missing claim can mean a concurrent confirmation/execution, an
            # expired action, a consumed approval, or a payload mismatch. Inspect
            # the durable scoped record so the agent never mistakes an in-flight
            # operation for a definite provider failure or dispatches it twice.
            latest = await store.get(
                action_id, tenant_id=tenant_id, user_id=user_id, session_id=session_id,
            )
            if latest is None:
                return ToolResult(
                    status="error", text="The approval is unavailable or no longer belongs to this session. No provider operation was started by this request.",
                    error_code="approval_unavailable", http_status=404, user_message="The approval is unavailable or expired.",
                )
            from package.app.agent.confirmation_engine import canonical_json, payload_digest
            request_matches = (
                latest.tool_id == tool_id
                and latest.payload_hash == payload_hash
                and payload_digest(arguments) == latest.payload_hash
                and canonical_json(latest.args) == canonical_json(arguments)
            )
            if not request_matches:
                return ToolResult(
                    status="error", text="The saved approval does not match this exact tool and argument payload. No provider operation was started.",
                    error_code="approval_payload_mismatch", http_status=409,
                    user_message="The approved action no longer matches the requested operation.",
                )
            if latest.status == "executing":
                return ToolResult(
                    status="in_progress", text="This approved action is already being processed by another request. No duplicate provider call was started.",
                    error_code="action_in_progress", user_message="The approved action is already in progress.",
                )
            if latest.status == "unknown":
                return ToolResult(
                    status="timeout", text="This approved action has an unknown provider outcome. Reconcile the provider state before retrying.",
                    error_code="provider_outcome_unknown", user_message="The provider outcome is unknown; do not repeat this write.",
                )
            if latest.status == "executed":
                return ToolResult.success(
                    "This approved action was already recorded as executed. No duplicate provider call was made; use a READ capability to verify the resulting resource state.",
                    data={"action_id": latest.action_id, "tool_id": latest.tool_id, "execution_status": "executed", "already_executed": True},
                )
            if latest.status == "expired":
                return ToolResult(
                    status="error", text="This approval has expired. The provider operation was not started by this request.",
                    error_code="approval_expired", http_status=410, user_message="The approval expired; request a new approval.",
                )
            return ToolResult(
                status="error", text="The approval is not in an executable state or its payload did not match. No provider operation was started.",
                error_code="approval_state_or_payload_mismatch", http_status=409,
                user_message="The approval is no longer valid for this exact action.",
            )
        provider_started = True
        result = await registry.dispatch_composite(
            user_id=user_id,
            plugin_name=plugin_name,
            tool_name=tool_name,
            arguments=arguments,
            confirmed=True,
            approval_verified=True,
            idempotency_key=action.idempotency_key,
            tenant_id=tenant_id,
            rate_limit_checked=True,
        )
        if not isinstance(result, ToolResult):
            result = ToolResult.from_legacy_text(str(result or ""))
        if not result.is_ok:
            http_status = result.http_status
            ambiguous = (
                result.status == "timeout"
                or (result.status == "error" and (
                    http_status is None or http_status >= 500 or http_status in {408, 425}
                ))
            )
            if ambiguous:
                # A timeout, 5xx, or untyped provider error may occur after the
                # remote service committed. Preserve the idempotency claim and
                # require reconciliation rather than permitting a duplicate write.
                await store.set_status(
                    action.action_id, "unknown", tenant_id=tenant_id,
                    user_id=user_id, session_id=session_id, allowed_current={"executing"},
                )
            else:
                await store.set_status(
                    action.action_id, "failed", tenant_id=tenant_id,
                    user_id=user_id, session_id=session_id, allowed_current={"executing"},
                )
                await store.release_execution_claim(action)
            return result
    except (asyncio.TimeoutError, TimeoutError):
        if not provider_started:
            if "action" in locals() and action is not None:
                try:
                    await store.set_status(
                        action.action_id, "failed", tenant_id=tenant_id,
                        user_id=user_id, session_id=session_id, allowed_current={"executing"},
                    )
                    await store.release_execution_claim(action)
                except Exception as status_exc:
                    logger.warning("confirmation_status_update_failed error_type=%s", type(status_exc).__name__)
            raise
        if "action" in locals() and action is not None:
            try:
                await store.set_status(
                    action.action_id, "unknown", tenant_id=tenant_id,
                    user_id=user_id, session_id=session_id, allowed_current={"executing"},
                )
            except Exception as status_exc:
                logger.warning("confirmation_timeout_status_update_failed error_type=%s", type(status_exc).__name__)
        # Keep the execution claim in place. The provider may have accepted the
        # write before the timeout, so automatic retry could duplicate it.
        return ToolResult(
            status="timeout",
            text="This write may have completed. Verify the provider state before retrying.",
            error_code="timeout",
        )
    except asyncio.CancelledError:
        # Cancellation after provider dispatch is an unknown outcome: the remote
        # service may have committed before the task was cancelled. Keep the
        # idempotency claim and require reconciliation rather than permitting a
        # duplicate retry. Before dispatch, the claim can safely be released.
        if "action" in locals() and action is not None:
            try:
                if provider_started:
                    await store.set_status(
                        action.action_id, "unknown", tenant_id=tenant_id,
                        user_id=user_id, session_id=session_id, allowed_current={"executing"},
                    )
                else:
                    await store.set_status(
                        action.action_id, "failed", tenant_id=tenant_id,
                        user_id=user_id, session_id=session_id, allowed_current={"executing"},
                    )
                    await store.release_execution_claim(action)
            except Exception as status_exc:
                logger.warning("confirmation_cancel_status_update_failed error_type=%s", type(status_exc).__name__)
        raise
    except PermissionError:
        # Authorization failures occur before plugin.execute and are definite.
        if "action" in locals() and action is not None:
            try:
                await store.set_status(
                    action.action_id, "failed", tenant_id=tenant_id,
                    user_id=user_id, session_id=session_id, allowed_current={"executing"},
                )
                await store.release_execution_claim(action)
            except Exception as status_exc:
                logger.warning("confirmation_status_update_failed error_type=%s", type(status_exc).__name__)
        raise
    except Exception:
        # After the dispatch boundary, an unclassified exception is ambiguous:
        # the provider may have accepted the operation before the failure. Keep
        # the claim and return a typed unknown result to the caller; do not let
        # the outer tool runtime misclassify this as an ordinary failure.
        if "action" in locals() and action is not None:
            try:
                if provider_started:
                    await store.set_status(
                        action.action_id, "unknown", tenant_id=tenant_id,
                        user_id=user_id, session_id=session_id, allowed_current={"executing"},
                    )
                    return ToolResult(
                        status="timeout",
                        text="The provider outcome is unknown. The operation may have completed; reconcile provider state before retrying.",
                        error_code="provider_outcome_unknown",
                    )
                await store.set_status(
                    action.action_id, "failed", tenant_id=tenant_id,
                    user_id=user_id, session_id=session_id, allowed_current={"executing"},
                )
                await store.release_execution_claim(action)
            except Exception as status_exc:
                logger.warning("confirmation_status_update_failed error_type=%s", type(status_exc).__name__)
                if provider_started:
                    return ToolResult(
                        status="timeout",
                        text="The provider outcome is unknown and could not be persisted. Reconcile provider state before retrying.",
                        error_code="provider_outcome_unknown",
                    )
        raise
    except BaseException:
        if "action" in locals() and action is not None and provider_started:
            try:
                await store.set_status(
                    action.action_id, "unknown", tenant_id=tenant_id,
                    user_id=user_id, session_id=session_id, allowed_current={"executing"},
                )
            except Exception as status_exc:
                logger.warning("confirmation_status_update_failed error_type=%s", type(status_exc).__name__)
        raise
    else:
        try:
            await store.set_status(
                action.action_id, "executed", tenant_id=tenant_id,
                user_id=user_id, session_id=session_id, allowed_current={"executing"},
            )
        except Exception as status_exc:
            # The provider returned success, but the durable action record could
            # not be advanced. Surface an uncertain result so the agent reconciles
            # provider state rather than claiming a fully recorded completion.
            logger.warning("confirmation_success_state_persist_failed error_type=%s", type(status_exc).__name__)
            try:
                await store.set_status(
                    action.action_id, "unknown", tenant_id=tenant_id,
                    user_id=user_id, session_id=session_id, allowed_current={"executing"},
                )
            except Exception:
                pass
            return ToolResult(
                status="timeout",
                text="The provider reported success, but the operation status could not be safely persisted. Verify the current provider state before relying on the result or retrying.",
                error_code="execution_state_persist_failed",
            )
        return result


async def internal_dispatch(
    response: Response,
    x_internal_secret: str = Header(default="", alias="X-Internal-Secret"),
) -> dict:
    """POST /api/chat-svc/internal/dispatch (route contract unchanged)."""
    if not constant_time_secret_match(x_internal_secret, settings.INTERNAL_SECRET):
        response.status_code = 401
        return {"message": "Unauthorized."}
    response.status_code = 400
    return {"message": "Use POST with JSON body {tool_name, arguments}"}


async def internal_dispatch_call(
    body: dict,
    response: Response,
    x_internal_secret: str = Header(default="", alias="X-Internal-Secret"),
    x_user_id: str = Header(default="", alias="X-User-Id"),
    x_lang: str = Header(default="en", alias="X-Lang"),
    x_tenant_id: str = Header(default="default", alias="X-Tenant-Id"),
) -> dict:
    """Internal dispatch endpoint; extra approval metadata is optional/backward-compatible."""
    if not constant_time_secret_match(x_internal_secret, settings.INTERNAL_SECRET):
        response.status_code = 401
        return {"message": "Unauthorized."}

    tool_name = str(body.get("tool_name") or "").strip()
    if not tool_name:
        response.status_code = 400
        return {"message": "Missing request data."}
    arguments = body.get("arguments") or {}
    if not isinstance(arguments, dict):
        response.status_code = 400
        return {"message": "Missing request data."}

    # The tenant comes only from the trusted header (set from the verified JWT by the
    # gateway, or by the MCP executor). A body value can never override it: otherwise
    # a caller could rotate tenant_id to dodge per-tenant rate limits or scope.
    header_tenant = str(x_tenant_id or "default")[:64]
    body_tenant = str(body.get("tenant_id") or "").strip()
    if body_tenant and body_tenant != header_tenant:
        response.status_code = 403
        return {"message": "Tenant mismatch."}

    try:
        result = await dispatch_tool_with_confirmation(
            user_id=x_user_id,
            tenant_id=header_tenant,
            session_id=str(body.get("session_id") or ""),
            plugin_name=str(body.get("plugin_name") or "").strip(),
            tool_name=tool_name,
            arguments=arguments,
            action_id=str(body.get("action_id") or ""),
            payload_hash=str(body.get("payload_hash") or ""),
        )
        if isinstance(result, ToolResult):
            return {"result": result.text, "is_error": not result.is_ok}
        return {"result": str(result), "is_error": False}
    except PermissionError as exc:
        return {"result": str(exc), "is_error": True, "error_type": "permission"}
    except ValueError as exc:
        response.status_code = 404
        return {"result": str(exc), "is_error": True, "error_type": "not_found"}
    except Exception as exc:
        logger.error(
            "internal_dispatch_call failed tool=%s user=%s error_type=%s",
            tool_name, x_user_id, type(exc).__name__,
        )
        return {
            "result": "The tool failed to complete. Please retry or reconnect the integration.",
            "is_error": True,
            "error_type": "execution",
        }
