"""Shared real-node integration harness for backend regression tests.

The graph nodes, live plugin registry, capability catalog, plan validator and
confirmation store are real. Only the planner/classifier LLM, provider transport,
plugin connection check and Redis service are scripted.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace as NS
from typing import Any

import fakeredis
import fakeredis.aioredis as fr

from package.app.agent import nodes, planner
from package.app.agent.planner import IntentPlan, PlanTask
from package.app.plugins import ratelimit as rl
from package.app.plugins import startup
from package.app.plugins.registry import plugin_registry
from package.app.plugins.tool_result import ToolResult

logging.disable(logging.CRITICAL)
startup.register_all_plugins()

SERVER = fakeredis.FakeServer()
CALLS: list[tuple[str, str, dict[str, Any], bool | None, str | None]] = []
PROVIDER: dict[tuple[str, str], Any] = {}
PLAN: dict[str, IntentPlan | None] = {"p": None}


def fake_redis(*_args, **_kwargs):
    return fr.FakeRedis(server=SERVER, decode_responses=True)


async def _plugin_ok(_user_id: str, _plugin: str) -> bool:
    return True


async def fake_dispatch(*args, **kwargs):
    """Fake the provider transport while retaining node/plan/registry paths."""
    if args:
        plugin, tool, arguments = args[1], args[2], args[3]
        confirmed = args[4] if len(args) > 4 else kwargs.get("confirmed")
    else:
        plugin = kwargs.get("plugin_name") or kwargs.get("plugin")
        tool = kwargs.get("tool_name") or kwargs.get("tool")
        arguments = kwargs.get("arguments") or kwargs.get("args") or {}
        confirmed = kwargs.get("confirmed")
    idempotency_key = kwargs.get("idempotency_key")
    CALLS.append((str(plugin), str(tool), dict(arguments), confirmed, idempotency_key))
    output = PROVIDER.get((str(plugin), str(tool)), ToolResult.success("ok"))
    if callable(output):
        output = output(dict(arguments))
    if isinstance(output, BaseException):
        raise output
    if isinstance(output, ToolResult):
        return output
    return ToolResult.from_legacy_text(str(output or ""))


class FakeLLM:
    """Scripted LLM used only by the real confirmation classifier."""
    def __init__(self):
        self.reply = None

    def bind(self, **_kwargs):
        return self

    async def ainvoke(self, messages):
        reply = self.reply(messages) if callable(self.reply) else self.reply
        return NS(content=reply)


LLM = FakeLLM()


async def _fake_plan(_text: str):
    return PLAN["p"]


def tasks_plan(*tasks: PlanTask, intent: str = "plugin_query") -> IntentPlan:
    sources = sorted({task.source for task in tasks})
    return IntentPlan(intent=intent, sources=sources, confidence=0.9, tasks=list(tasks))


def base_state(
    question: str,
    user: str = "U1",
    tenant: str = "T1",
    session: str = "S1",
    pending=None,
    tz: str = "Asia/Kolkata",
    timezone_confirmed: bool = True,
) -> dict[str, Any]:
    return {
        "messages": [],
        "original_question": question,
        "conversation_summary": "",
        "user_id": user,
        "tenant_id": tenant,
        "session_id": session,
        "user_role": "MEMBER",
        "timezone": tz,
        "timezone_source": "profile" if timezone_confirmed else "unknown",
        "timezone_confirmed": timezone_confirmed,
        "memory": {},
        "pending_actions": pending or [],
        "envelopes": [],
        "rag_chunks": [],
        "evidence": [],
        "trace_id": "test-trace",
    }


async def turn(question: str, state_extra: dict | None = None, **kwargs):
    state = base_state(question, **kwargs)
    state.update(state_extra or {})
    for node in (nodes.intent_node, nodes.auth_node, nodes.tool_dispatch_node):
        if state.get("direct_response") and node is nodes.tool_dispatch_node:
            break
        state.update(await node(state) or {})
    return state


async def pending_for(user: str = "U1", tenant: str = "T1", session: str = "S1"):
    from package.app.agent.confirmation_engine import PendingActionStore

    store = PendingActionStore(fake_redis(), 900)
    items = await store.list_pending(tenant_id=tenant, user_id=user, session_id=session)
    return [action.to_dict() for action in items]


def install_harness(monkeypatch) -> None:
    """Install scripted seams; caller should use the per-test fixture."""
    import package.app.agent.llm_factory as llm_factory

    monkeypatch.setattr(rl, "_get_redis", fake_redis)
    monkeypatch.setattr(nodes, "_plugin_status", _plugin_ok)
    monkeypatch.setattr(plugin_registry, "dispatch_composite", fake_dispatch)
    monkeypatch.setattr(nodes.PLANNER, "plan", lambda text, context, state: _fake_plan(text))
    monkeypatch.setattr(llm_factory, "get_llm", lambda *_args, **_kwargs: LLM)


async def reset_harness() -> None:
    CALLS.clear()
    PROVIDER.clear()
    PLAN["p"] = None
    LLM.reply = None
    redis = fake_redis()
    await redis.flushall()
    await redis.aclose()


async def approve_reply(action_ids: list[str], *, intent: str = "approve_one") -> None:
    LLM.reply = lambda _messages: json.dumps({
        "intent": intent,
        "target_action_ids": action_ids,
        "confidence": 0.97,
    })
