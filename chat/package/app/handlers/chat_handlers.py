"""
chat/handlers/chat_handlers.py
HTTP routes and the direct SSE endpoint.

The SSE contract is typed: status/selector/token/error/done are transport
metadata and are never persisted as chat content.
"""
from __future__ import annotations

import json
import logging
import hmac
import asyncio
from datetime import datetime, timezone
from typing import Any, AsyncGenerator

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from package.app.handlers.internal.dispatch import internal_dispatch, internal_dispatch_call
from package.app.handlers.plugins.plugin_health import plugin_health, tool_schemas
from package.app.handlers.plugins.plugin_list import list_plugins
from package.app.handlers.plugins.plugin_connect import connect_plugin, disconnect_plugin
from package.app.handlers._helpers import (
    ensure_session_sync,
    load_history_sync,
    save_assistant_message_sync,
)
from sharedlib.chat.messages import encode_message
from package.app.db import get_sync_session
from sharedlib.db.models import ChatSession, ChatMessage
from package.app.settings import settings
from sqlalchemy import select

logger = logging.getLogger(__name__)

# Keep strong references to short-lived post-response tasks until they complete.
_background_summary_tasks: set[asyncio.Task] = set()


def _schedule_conversation_summary(session_id: str, tenant_id: str, user_id: str) -> None:
    async def _run() -> None:
        from package.app.agent.conversation_summary import summarize_session_after_response
        await summarize_session_after_response(session_id, tenant_id, user_id)

    task = asyncio.create_task(_run(), name="conversation-summary")
    _background_summary_tasks.add(task)
    task.add_done_callback(_background_summary_tasks.discard)


router = APIRouter()


def _sse_event(event_type: str, payload: dict[str, Any] | None = None) -> bytes:
    """Encode one standards-compliant SSE event."""
    body = json.dumps(payload or {}, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event_type}\ndata: {body}\n\n".encode("utf-8")


def _parse_action_message(message: str) -> tuple[str, dict[str, Any] | None, str]:
    """Return transport message, action payload and user-visible label."""
    prefix = "__WL_ACTION__"
    if not message.startswith(prefix):
        return message, None, message
    try:
        action = json.loads(message[len(prefix):])
    except (TypeError, ValueError, json.JSONDecodeError):
        return message, None, "Requested action"
    if not isinstance(action, dict):
        return message, None, "Requested action"
    label = str(action.get("label") or "").strip()
    action_name = str(action.get("action") or "").strip()
    if not label and action_name == "document_summary":
        label = "Summarize selected document"
    if not label:
        label = "Requested action"
    return message, action, label


async def _sse_stream(
    session_id: str,
    message: str,
    user_id: str,
    user_role: str = "MEMBER",
    tenant_id: str = "default",
    display_message: str | None = None,
    timezone_name: str = "UTC",
    timezone_source: str = "unknown",
    timezone_confirmed: bool = False,
) -> AsyncGenerator[bytes, None]:
    """Run the agent and yield typed SSE events without starving the event loop."""
    from package.app.agent.agent import stream_agent_response
    import asyncio

    agent_message, action, inferred_display = _parse_action_message(message)
    visible_user_message = (display_message or inferred_display or message).strip()
    if not visible_user_message:
        visible_user_message = "Requested action"

    if not user_id:
        yield _sse_event("error", {"message": "Your account could not be identified."})
        yield _sse_event("done", {})
        return

    def _prepare_turn() -> list | None:
        """Blocking DB work (session check, user-message insert, history load).

        Runs in a worker thread so the event loop keeps serving other streams.
        Returns None when the session does not belong to the caller.
        """
        with get_sync_session() as db:
            ensure_session_sync(session_id, db, user_id=user_id, tenant_id=tenant_id)
            session = db.execute(
                select(ChatSession).where(
                    ChatSession.session_id == session_id,
                    ChatSession.tenant_id == tenant_id,
                )
            ).scalars().first()
            if not session or session.user_id != user_id:
                return None
            db.add(ChatMessage(
                session_id=session_id,
                role="user",
                content=encode_message(
                    visible_user_message,
                    message_type="action" if action else "text",
                    data=action,
                ),
            ))
            session.updated_at = datetime.now(timezone.utc)
            db.commit()
            return load_history_sync(session_id, db, user_id=user_id, tenant_id=tenant_id)

    history = await asyncio.to_thread(_prepare_turn)
    if history is None:
        yield _sse_event("error", {"message": "This chat does not belong to your account."})
        yield _sse_event("done", {})
        return

    visible_text: list[str] = []
    structured_assistant: dict[str, Any] | None = None
    collected_sources: list[dict[str, Any]] = []
    error_text: str | None = None
    done_seen = False
    done_data: dict[str, Any] = {}

    async def pump(queue: asyncio.Queue):
        try:
            # Keep provider/inter-service HTTP connections alive for the duration
            # of this chat turn, then close them before returning to the server loop.
            from sharedlib.http_client import request_scoped_http_clients

            async with request_scoped_http_clients():
                async for event in stream_agent_response(
                    history,
                    session_id,
                    user_id=user_id,
                    user_role=user_role,
                    tenant_id=tenant_id,
                    current_message=agent_message,
                    timezone_name=timezone_name,
                    timezone_source=timezone_source,
                    timezone_confirmed=timezone_confirmed,
                ):
                    await queue.put(event)
        except Exception as exc:
            logger.exception("Agent pump error session=%s: %s", session_id, exc)
            await queue.put({"type": "error", "data": {"message": "Something went wrong while processing your request. Please try again."}})
            await queue.put({"type": "done", "data": {}})
        finally:
            await queue.put(None)

    def _persist_assistant() -> None:
        try:
            if structured_assistant:
                save_assistant_message_sync(
                    session_id,
                    structured_assistant["content"],
                    message_type="document_selector",
                    data=structured_assistant["data"],
                    user_id=user_id,
                    tenant_id=tenant_id,
                )
            elif visible_text:
                history_data: dict[str, Any] = {
                    "intent": done_data.get("intent", ""),
                    "document_ids": done_data.get("document_ids", []),
                }
                if collected_sources:
                    history_data["sources"] = collected_sources
                save_assistant_message_sync(
                    session_id,
                    "".join(visible_text),
                    message_type="text",
                    data=history_data if any(history_data.values()) else None,
                    user_id=user_id,
                    tenant_id=tenant_id,
                )
            elif error_text:
                save_assistant_message_sync(
                    session_id, error_text, user_id=user_id, tenant_id=tenant_id,
                )
        except Exception as exc:
            logger.warning("SSE save failed session=%s: %s", session_id, exc)

    queue: asyncio.Queue = asyncio.Queue(maxsize=64)
    task = asyncio.create_task(pump(queue))
    try:
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), timeout=10.0)
            except asyncio.TimeoutError:
                # Keep the HTTP connection alive during slow document map/reduce or
                # plugin calls. Emit a real status event as well as an SSE comment so
                # the browser has visible progress instead of looking frozen.
                yield b": keep-alive\n\n"
                yield _sse_event("status", {"message": "Still working on your request..."})
                continue

            if event is None:
                break

            event_type = str(event.get("type") or "token")
            payload = event.get("data") or {}

            if event_type == "token":
                text = str(payload.get("text") or "")
                if text:
                    visible_text.append(text)
                    yield _sse_event("token", {"text": text})
            elif event_type == "replace":
                # Final reconciled answer supersedes the streamed draft; persist what
                # the user now sees so follow-ups read the verified text.
                final_text = str(payload.get("text") or "")
                if final_text:
                    visible_text[:] = [final_text]
                    yield _sse_event("replace", {"text": final_text})
            elif event_type == "status":
                message_text = str(payload.get("message") or "Working...")
                yield _sse_event("status", {"message": message_text})
            elif event_type == "document_selector":
                documents = payload.get("documents") or []
                selector_prompt = str(payload.get("prompt") or "Which document would you like me to continue with?")
                operation = str(payload.get("operation") or "document_summary")
                action_label = str(payload.get("action_label") or "Continue")
                multi_select = bool(payload.get("multi_select"))
                structured_assistant = {
                    "type": "document_selector",
                    "content": selector_prompt,
                    "data": {
                        "documents": documents,
                        "prompt": selector_prompt,
                        "operation": operation,
                        "action_label": action_label,
                        "multi_select": multi_select,
                    },
                }
                yield _sse_event("document_selector", structured_assistant["data"])
            elif event_type == "error":
                error_text = str(payload.get("message") or "Something went wrong.")
                yield _sse_event("error", {"message": error_text})
            elif event_type == "activity":
                yield _sse_event("activity", payload)
            elif event_type == "source_discovered":
                collected_sources.append(payload)
                yield _sse_event("source_discovered", payload)
            elif event_type == "verification_complete":
                _allowed_verdicts = {"verified", "unverified", "skipped", "failed"}
                _verdict = str(payload.get("verdict") or "skipped")
                if _verdict not in _allowed_verdicts:
                    _verdict = "skipped"
                _reason = str(payload.get("reason") or "")[:200]
                yield _sse_event("verification_complete", {"verdict": _verdict, "reason": _reason})
            elif event_type == "done":
                done_seen = True
                done_data = dict(payload) if isinstance(payload, dict) else {}
                yield _sse_event("done", done_data)
            else:
                logger.warning("Ignoring unknown agent SSE event type=%s", event_type)

        if not done_seen:
            error_text = error_text or "The response stream ended unexpectedly. Please try again."
            yield _sse_event("error", {"message": error_text})
            yield _sse_event("done", {})
    finally:
        if not task.done():
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("Agent pump cleanup failed session=%s", session_id)
        # Persist whatever the user has already seen. This runs in ``finally`` so a
        # client disconnect (GeneratorExit / cancellation) no longer drops the reply,
        # and in a worker thread so it never blocks the event loop. It is shielded so
        # a second cancellation cannot interrupt the write.
        persisted = False
        try:
            await asyncio.shield(asyncio.to_thread(_persist_assistant))
            persisted = bool(structured_assistant or visible_text)
        except Exception:
            logger.warning("SSE save scheduling failed session=%s", session_id)
        # Run after the done event and after the assistant message is durable. This
        # task never delays the SSE response and does not add/change any event type.
        if done_seen and persisted and user_id and tenant_id:
            try:
                _schedule_conversation_summary(session_id, tenant_id, user_id)
            except Exception as exc:
                logger.warning("conversation_summary_schedule_failed error_type=%s", type(exc).__name__)



@router.post("/stream")
async def chat_stream_sse(request: Request):
    provided_secret = request.headers.get("x-internal-secret", "")
    expected_secret = str(settings.INTERNAL_SECRET or "")
    if not expected_secret or not hmac.compare_digest(
        provided_secret.encode("utf-8"), expected_secret.encode("utf-8")
    ):
        return JSONResponse(status_code=401, content={"message": "Unauthorized internal request"})

    body = await request.json()
    session_id = (body.get("session_id") or "").strip()
    message = (body.get("message") or "").strip()
    display_message = (body.get("display_message") or "").strip() or None
    user_id = request.headers.get("x-user-id") or ""
    user_role = request.headers.get("x-user-role") or "MEMBER"
    tenant_id = request.headers.get("x-tenant-id") or "default"
    timezone_name = request.headers.get("x-user-timezone") or "UTC"
    timezone_source = request.headers.get("x-user-timezone-source") or "unknown"
    timezone_confirmed = request.headers.get("x-user-timezone-confirmed", "false").lower() == "true"

    if not session_id or not message:
        return JSONResponse(status_code=400, content={"message": "Missing session_id or message"})

    return StreamingResponse(
        _sse_stream(
            session_id, message, user_id, user_role=user_role, tenant_id=tenant_id,
            display_message=display_message, timezone_name=timezone_name,
            timezone_source=timezone_source, timezone_confirmed=timezone_confirmed,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


router.add_api_route("/ping", lambda: {"pong": True}, methods=["GET"])
router.add_api_route("/internal/dispatch", internal_dispatch, methods=["POST"])
router.add_api_route("/internal/dispatch/call", internal_dispatch_call, methods=["POST"])
router.add_api_route("/tools/schemas", tool_schemas, methods=["GET"])
router.add_api_route("/health/plugins", plugin_health, methods=["GET"])
router.add_api_route("/plugins", list_plugins, methods=["GET"])
router.add_api_route("/plugins/{plugin_name}/connect", connect_plugin, methods=["POST"])
router.add_api_route("/plugins/{plugin_name}/connect", disconnect_plugin, methods=["DELETE"])
