"""Graph nodes around the dynamic agent loop.

Natural-language requests, including approval and cancellation replies, are routed
through the LLM agent. This node only normalizes the structured UI transport
protocol; it does not classify message text or choose a business action.
"""
from __future__ import annotations

import json
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from package.app.agent.state import AgentState

_ACTION_PREFIX = "__WL_ACTION__"


def _last_human(state: AgentState) -> HumanMessage | None:
    return next((m for m in reversed(state.get("messages", [])) if isinstance(m, HumanMessage)), None)


def parse_action_message(message: str) -> dict[str, Any] | None:
    """Parse the structured UI protocol token (not natural-language routing)."""
    if not str(message or "").startswith(_ACTION_PREFIX):
        return None
    try:
        payload = json.loads(str(message)[len(_ACTION_PREFIX):])
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


async def load_context_node(state: AgentState) -> dict[str, Any]:
    """Resolve the current message and structured UI action payload only."""
    messages = [m for m in state.get("messages", []) if not isinstance(m, SystemMessage)]
    human = _last_human(state)
    raw = str(human.content).strip() if human else ""
    action = parse_action_message(raw)
    question = raw
    if action:
        label = str(action.get("label") or action.get("action") or "Requested action")
        question = f"{label}\nUser interface action (structured data): {json.dumps(action, ensure_ascii=False)}"
    corpus = "\n".join(str(m.content) for m in messages if isinstance(m, HumanMessage))
    return {
        "original_question": question,
        "user_text_corpus": corpus,
        "conversation_summary": "",
        "direct_response": False,
        "approved_steps": [],
    }


def route_after_context(state: AgentState) -> str:
    """All natural-language decisions are made by the LLM agent loop."""
    return "respond" if state.get("direct_response") else "agent_loop"
