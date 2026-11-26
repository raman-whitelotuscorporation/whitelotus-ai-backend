"""
Regression test for document_resolver empty user_id handling.

Root cause: test_v1_documents.py test_no_identity_never_resolves passed
user="" kwarg to _resolve() helper, but _resolve() hardcoded user_id="u1",
so the empty-user guard in resolve_documents was never exercised.

Fix: _resolve() now accepts and forwards the user kwarg as user_id.
"""
from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, patch

from package.app.agent import document_resolver as dr
from package.app.agent.planner import IntentPlan


async def test_empty_user_id_returns_account_prompt():
    """resolve_documents with empty user_id must return a prompt about account identity."""
    plan = IntentPlan(
        intent="document_operation",
        operation="summarize",
        scope="single",
        target="Project Plan",
    )
    catalog = {
        "status": "ok",
        "documents": [
            {"doc_id": "d1", "source": "Project Plan.pdf", "status": "COMPLETED"}
        ],
    }
    import package.app.agent.tools as _tools  # noqa: F401 — ensures module is registered
    with patch(
        "package.app.agent.tools.fetch_knowledge_documents_result",
        AsyncMock(return_value=catalog),
    ):
        result = await dr.resolve_documents(
            "review project plan",
            plan,
            "",          # empty user_id
            "MEMBER",
        )

    assert not result.documents
    assert not result.selected_ids
    assert "account" in result.prompt.lower()
