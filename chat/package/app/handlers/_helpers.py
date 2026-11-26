"""
chat/handlers/_helpers.py
Shared synchronous DB helpers used by BaseHandler.process().
"""
from __future__ import annotations
import logging
import hmac
from datetime import datetime, timezone

from sqlalchemy import select, desc
from sqlalchemy.orm import Session

from sharedlib.db.models import ChatSession, ChatMessage
from sharedlib.chat.messages import decode_message, encode_message
from package.app.settings import settings
from package.app.db import get_sync_session

logger = logging.getLogger(__name__)


def is_trusted_internal_request(provided_secret: str) -> bool:
    """Validate the shared secret used by the REST gateway for internal calls."""
    expected = str(settings.INTERNAL_SECRET or "")
    if not expected:
        return False
    return hmac.compare_digest(
        str(provided_secret or "").encode("utf-8"),
        expected.encode("utf-8"),
    )


# ── Sync (used by BaseHandler.process) ───────────────────────────────────────

def ensure_session_sync(
    session_id: str,
    db: Session,
    user_id: str = "",
    tenant_id: str = "default",
) -> None:
    tenant_id = (tenant_id or "default")[:64]
    existing = db.execute(
        select(ChatSession).where(
            ChatSession.session_id == session_id,
            ChatSession.tenant_id == tenant_id,
        )
    ).scalars().first()
    if not existing:
        # A globally existing session in another tenant is not adopted/reassigned.
        conflict = db.execute(
            select(ChatSession.session_id).where(ChatSession.session_id == session_id)
        ).first()
        if conflict:
            return
        db.add(ChatSession(session_id=session_id, user_id=user_id or None, tenant_id=tenant_id))
        db.commit()
        logger.info("Auto-created session for user=%s", user_id)
    elif user_id and not existing.user_id:
        # Fail closed: an ownerless legacy session must be claimed only by an
        # explicit creation flow, not by a chat request.
        return


def load_history_sync(
    session_id: str, db: Session, *, user_id: str = "", tenant_id: str = "default",
) -> list[dict]:
    if not session_id or not user_id:
        return []
    rows = db.execute(
        select(ChatMessage)
        .join(ChatSession, ChatSession.session_id == ChatMessage.session_id)
        .where(
            ChatMessage.session_id == session_id,
            ChatSession.tenant_id == (tenant_id or "default")[:64],
            ChatSession.user_id == user_id,
        )
        .order_by(desc(ChatMessage.created_at))
        .limit(settings.MAX_HISTORY_MESSAGES + settings.HISTORY_DIGEST_EXTRA_MESSAGES)
    ).scalars().all()
    history: list[dict] = []
    for message in reversed(rows):
        decoded = decode_message(message.content, role=message.role)
        if decoded is None:
            continue
        # LangGraph only needs conversational text. Structured UI state is
        # persisted for history rendering but must not leak transport markers
        # into the model context.
        history.append({
            "role": decoded["role"],
            "content": decoded.get("content", ""),
            "type": decoded.get("type", "text"),
            "data": decoded.get("data", {}),
        })
    return history


def save_message_sync(
    session_id: str,
    *,
    role: str,
    content: str = "",
    message_type: str = "text",
    data: dict | None = None,
    user_id: str = "",
    tenant_id: str = "default",
) -> None:
    if not session_id or not user_id:
        logger.warning("message_save_skipped: missing authenticated scope")
        return
    with get_sync_session() as db:
        session = db.execute(
            select(ChatSession).where(
                ChatSession.session_id == session_id,
                ChatSession.tenant_id == (tenant_id or "default")[:64],
                ChatSession.user_id == user_id,
            )
        ).scalars().first()
        if not session:
            logger.warning("message_save_skipped: session scope mismatch")
            return
        db.add(ChatMessage(
            session_id=session_id,
            role=role,
            content=encode_message(content, message_type=message_type, data=data),
        ))
        session.updated_at = datetime.now(timezone.utc)
        db.add(session)
        db.commit()


def save_user_message_sync(
    session_id: str,
    content: str,
    *,
    message_type: str = "text",
    data: dict | None = None,
    user_id: str = "",
    tenant_id: str = "default",
) -> None:
    save_message_sync(
        session_id,
        role="user",
        content=content,
        message_type=message_type,
        data=data,
        user_id=user_id,
        tenant_id=tenant_id,
    )


def save_assistant_message_sync(
    session_id: str,
    content: str,
    *,
    message_type: str = "text",
    data: dict | None = None,
    user_id: str = "",
    tenant_id: str = "default",
) -> None:
    save_message_sync(
        session_id,
        role="assistant",
        content=content,
        message_type=message_type,
        data=data,
        user_id=user_id,
        tenant_id=tenant_id,
    )
