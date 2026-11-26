"""Knowledge-base write operations (create, update, delete, publish).

Reads (search, read, list) stay in-process tools; the operations here change data, so
they are plugin tools: they get the same permission policy, rate limit, frozen
PendingAction and user confirmation as every other WRITE/DESTRUCTIVE tool. They talk
to the RAG service over its signed message exchange. Uploading a binary file is not a
chat operation and stays on the document upload endpoint.
"""
from __future__ import annotations

import logging
import uuid
from typing import Any

from package.app.plugins.base import BasePlugin, ToolCategory, ToolDefinition
from package.app.plugins.tool_result import ToolResult
from package.app.settings import settings

logger = logging.getLogger(__name__)

_RAG_TIMEOUT_SECONDS = 150.0


class KnowledgeBasePlugin(BasePlugin):
    @property
    def name(self) -> str:
        return "knowledge_base"

    @property
    def display_name(self) -> str:
        return "Knowledge Base"

    @property
    def description(self) -> str:
        return "Create, edit, publish and delete the company knowledge-base documents you own."

    @property
    def requires_connection(self) -> bool:
        return False

    def get_tools(self) -> list[ToolDefinition]:
        return [
            ToolDefinition(
                name="create_document",
                description="Add a new text document to the knowledge base. File uploads are done in the document uploader, not here.",
                category=ToolCategory.WRITE,
                params={
                    "source": {"type": "string", "description": "Document title or file-style name, at most 255 characters"},
                    "text": {"type": "string", "description": "Complete document text"},
                },
                required_params=["source", "text"],
                requires_confirmation=True,
                timeout_seconds=150,

                produces=['knowledge_document'],
                operation_kind="create",
                operation_resource="knowledge_document"),
            ToolDefinition(
                name="update_document",
                description=(
                    "Replace the full text of a knowledge-base document that was created from text and is owned by the user. "
                    "Documents created from an uploaded file cannot be edited this way."
                ),
                category=ToolCategory.WRITE,
                params={
                    "document_id": {"type": "string", "description": "Document id from a document listing"},
                    "text": {"type": "string", "description": "Complete new document text"},
                },
                required_params=["document_id", "text"],
                requires_confirmation=True,
                timeout_seconds=150,

                entity_params={'document_id': 'knowledge_document'},
                entity_id_fields={'document_id': ['doc_id', 'document_id', 'id']},
                produces=['knowledge_document'],
                operation_kind="update",
                operation_resource="knowledge_document"),
            ToolDefinition(
                name="publish_document",
                description="Make a completed knowledge-base document visible to the whole company, or hide it again. Administrators only.",
                category=ToolCategory.WRITE,
                params={
                    "document_id": {"type": "string", "description": "Document id from a document listing"},
                    "company_visible": {"type": "boolean", "default": True, "description": "True to publish, false to unpublish"},
                },
                required_params=["document_id"],
                requires_confirmation=True,

                entity_params={'document_id': 'knowledge_document'},
                entity_id_fields={'document_id': ['doc_id', 'document_id', 'id']},
                produces=['knowledge_document'],
                operation_kind="update",
                operation_resource="knowledge_document"),
            ToolDefinition(
                name="delete_document",
                description="Permanently delete a knowledge-base document and its search index. This cannot be undone.",
                category=ToolCategory.DESTRUCTIVE,
                params={
                    "document_id": {"type": "string", "description": "Document id from a document listing"},
                },
                required_params=["document_id"],
                requires_confirmation=True,

                entity_params={'document_id': 'knowledge_document'},
                entity_id_fields={'document_id': ['doc_id', 'document_id', 'id']},
                operation_kind="delete",
                operation_resource="knowledge_document"),
        ]

    async def _role(self, user_id: str, tenant_id: str) -> str:
        """The user's role from the canonical user row (never from the model or a header)."""
        from sqlalchemy import select
        from sharedlib.db.database import AsyncSessionLocal
        from sharedlib.db.models import User

        async with AsyncSessionLocal() as session:
            row = (await session.execute(
                select(User.role, User.tenant_id).where(User.user_id == user_id)
            )).first()
        if row is None:
            return ""
        role = row[0]
        return str(getattr(role, "value", role) or "MEMBER").upper()

    async def _rag(self, method: str, request: dict[str, Any], user_id: str, tenant_id: str):
        from sharedlib.communication import acall_service
        from sharedlib.security import compute_message_sig

        corr_id = str(uuid.uuid4())
        signature = compute_message_sig(settings.INTERNAL_SECRET, method, user_id, tenant_id, corr_id)
        return await acall_service(
            request_data={"method": method, "request": request},
            destination=settings.EXCHANGE_RAG,
            source=settings.EXCHANGE_CHAT,
            corr_id=corr_id,
            timeout=_RAG_TIMEOUT_SECONDS,
            meta_extra={"x-wl-sig": signature},
        )

    async def execute(self, tool_name: str, arguments: dict, user_id: str = "", tenant_id: str = "default"):
        if not user_id:
            return ToolResult("error", "Account identity is unavailable.", error_code="unauthenticated",
                              user_message="Account identity is unavailable.")
        try:
            role = await self._role(user_id, tenant_id)
        except Exception as exc:
            logger.warning("knowledge_base role lookup failed: %s", type(exc).__name__)
            role = ""
        if not role:
            return ToolResult("error", "Your account could not be verified.", error_code="unauthenticated",
                              user_message="Your account could not be verified.")
        base = {"user_id": user_id, "user_role": role, "tenant_id": tenant_id}

        if tool_name == "create_document":
            source = str(arguments.get("source") or "").strip()
            text = str(arguments.get("text") or "")
            if not source or len(source) > 255 or not text.strip():
                message = "A title (up to 255 characters) and non-empty text are required."
                return ToolResult("error", message, error_code="invalid_arguments", user_message=message)
            method, request = "ingest_text", {**base, "source": source, "text": text}
        elif tool_name == "update_document":
            if not str(arguments.get("document_id") or "").strip() or not str(arguments.get("text") or "").strip():
                message = "document_id and non-empty text are required."
                return ToolResult("error", message, error_code="invalid_arguments", user_message=message)
            method, request = "document_update_text", {**base, "doc_id": arguments["document_id"], "text": arguments["text"]}
        elif tool_name == "publish_document":
            if role != "ADMIN":
                message = "Only administrators can publish company documents."
                return ToolResult("error", message, error_code="forbidden", user_message=message)
            method, request = "document_publish", {
                **base, "doc_id": arguments.get("document_id"), "company_visible": bool(arguments.get("company_visible", True)),
            }
        elif tool_name == "delete_document":
            method, request = "document_delete", {**base, "doc_id": arguments.get("document_id")}
        else:
            raise ValueError(f"Unknown tool: {tool_name}")

        try:
            response = await self._rag(method, request, user_id, tenant_id)
        except Exception as exc:
            logger.warning("knowledge_base rpc failed tool=%s error_type=%s", tool_name, type(exc).__name__)
            return ToolResult.timed_out("The knowledge-base service did not respond. Nothing was confirmed as changed.")

        code = int(response.get("code") or 500)
        payload = response.get("response")
        if code in (200, 201):
            data = payload if isinstance(payload, dict) else {}
            summary = {
                "create_document": "Document added to the knowledge base.",
                "update_document": "Document text updated and re-indexed.",
                "publish_document": "Document visibility updated.",
                "delete_document": "Document deleted.",
            }[tool_name]
            return ToolResult.success(summary, data=data)
        detail = str(payload if isinstance(payload, str) else (response.get("message") or ""))[:200]
        if code == 409:
            return ToolResult("error", detail or "That change conflicts with the document's current state.",
                              error_code="conflict", user_message=detail or "That change conflicts with the document's current state.")
        return ToolResult.from_http_status(code, detail or f"Knowledge-base operation failed (code {code}).")

    async def health_check(self) -> bool:
        return True
