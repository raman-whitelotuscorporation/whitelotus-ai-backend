from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock
import sys
import types
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from package.app.agent.confirmation_engine import (
    Classification,
    PendingActionStore,
    apply_confirmation_decision,
    classify_confirmation_reply,
    parse_classification,
    payload_digest,
)
from package.app.handlers.internal.dispatch import dispatch_tool_with_confirmation


class FakeRedis:
    """Small async Redis-compatible test double with atomic SET NX semantics."""
    def __init__(self, clock=lambda: 1000.0):
        self.clock = clock
        self.data: dict[str, tuple[object, float | None]] = {}
        self.sets: dict[str, set[str]] = {}
        self.lock = asyncio.Lock()

    def _expire(self, key: str) -> None:
        entry = self.data.get(key)
        if entry and entry[1] is not None and entry[1] <= self.clock():
            self.data.pop(key, None)
        if key in self.sets:
            expiry = self.data.get(f"__set_expiry__:{key}")
            if expiry and expiry[1] is not None and expiry[1] <= self.clock():
                self.sets.pop(key, None)
                self.data.pop(f"__set_expiry__:{key}", None)

    async def get(self, name):
        self._expire(name)
        entry = self.data.get(name)
        return entry[0] if entry else None

    async def set(self, name, value, ex=None, nx=False):
        async with self.lock:
            self._expire(name)
            if nx and name in self.data:
                return None
            expires = self.clock() + int(ex) if ex is not None else None
            self.data[name] = (value, expires)
            return True

    async def setex(self, name, time, value):
        async with self.lock:
            self.data[name] = (value, self.clock() + int(time))
            return True

    async def sadd(self, name, *values):
        self._expire(name)
        bucket = self.sets.setdefault(name, set())
        before = len(bucket)
        bucket.update(str(v) for v in values)
        return len(bucket) - before

    async def smembers(self, name):
        self._expire(name)
        return set(self.sets.get(name, set()))

    async def srem(self, name, *values):
        self._expire(name)
        bucket = self.sets.get(name, set())
        before = len(bucket)
        bucket.difference_update(str(v) for v in values)
        return before - len(bucket)

    async def expire(self, name, seconds):
        if name in self.sets:
            self.data[f"__set_expiry__:{name}"] = ("1", self.clock() + int(seconds))
            return True
        if name in self.data:
            self.data[name] = (self.data[name][0], self.clock() + int(seconds))
            return True
        return False

    async def delete(self, *names):
        removed = 0
        for name in names:
            removed += int(name in self.data) + int(name in self.sets)
            self.data.pop(name, None)
            self.sets.pop(name, None)
            self.data.pop(f"__set_expiry__:{name}", None)
        return removed

    async def aclose(self):
        return None


class FakeRegistry:
    def __init__(self, category="WRITE", requires_confirmation=False):
        self.tool_def = SimpleNamespace(
            category=SimpleNamespace(value=category),
            requires_confirmation=requires_confirmation,
        )
        self.plugin = SimpleNamespace(name="email")
        self.provider_calls = []
        self.dispatch_result = "sent"

    def find_tool_by_composite(self, plugin_name, tool_name):
        if plugin_name == "email" and tool_name == "gmail_send":
            return self.plugin, self.tool_def
        return None, None

    def find_tool(self, tool_name):
        if tool_name == "gmail_send":
            return self.plugin, self.tool_def
        return None, None

    async def dispatch_composite(self, **kwargs):
        self.provider_calls.append(kwargs)
        return self.dispatch_result


def identity():
    return {"tenant_id": "tenant-a", "user_id": "user-1", "session_id": "session-1"}


async def make_action(redis, *, args=None, scope=None, ttl=900):
    scope = scope or identity()
    store = PendingActionStore(redis, ttl_seconds=ttl)
    action = await store.create(
        **scope,
        tool_id="email.gmail_send",
        args=args or {"to": "manager@example.com", "subject": "Report"},
    )
    return store, action


@pytest.mark.asyncio
async def test_store_supports_multiple_actions_and_scopes_them_by_tenant_user_session():
    redis = FakeRedis()
    store, first = await make_action(redis)
    second = await store.create(
        **identity(), tool_id="email.gmail_send", args={"to": "other@example.com"},
    )
    pending = await store.list_pending(**identity())
    assert {a.action_id for a in pending} == {first.action_id, second.action_id}
    assert await store.list_pending(tenant_id="tenant-b", user_id="user-1", session_id="session-1") == []
    assert await store.list_pending(tenant_id="tenant-a", user_id="user-2", session_id="session-1") == []
    assert await store.list_pending(tenant_id="tenant-a", user_id="user-1", session_id="session-2") == []


@pytest.mark.asyncio
async def test_approved_action_record_survives_deadline_long_enough_to_mark_expired():
    now = [1000.0]
    redis = FakeRedis(clock=lambda: now[0])
    store = PendingActionStore(redis, ttl_seconds=5, clock=lambda: now[0])
    action = await store.create(
        **identity(), tool_id="email.gmail_send",
        args={"to": "manager@example.com", "subject": "Report"},
    )
    approved = await store.set_status(
        action.action_id, "approved", **identity(), allowed_current={"pending"},
    )
    assert approved is not None and approved.status == "approved"
    now[0] += 6
    expired = await store.get(action.action_id, **identity())
    assert expired is not None and expired.status == "expired"


@pytest.mark.asyncio
async def test_expired_action_is_rejected():
    now = [1000.0]
    redis = FakeRedis(clock=lambda: now[0])
    store = PendingActionStore(redis, ttl_seconds=5, clock=lambda: now[0])
    action = await store.create(
        **identity(), tool_id="email.gmail_send",
        args={"to": "manager@example.com", "subject": "Report"},
    )
    now[0] += 6
    expired = await store.get(action.action_id, **identity())
    assert expired is not None
    assert expired.status == "expired"
    assert await store.claim_for_execution(
        action.action_id, **identity(), tool_id=action.tool_id,
        args=action.args, payload_hash=action.payload_hash,
    ) is None


@pytest.mark.parametrize("raw", [
    "not-json",
    '{"intent":"approve_one","target_action_ids":[],"confidence":0.99}',
    '{"intent":"approve_one","target_action_ids":["unknown"],"confidence":0.99}',
    '{"intent":"approve_one","target_action_ids":["a"],"confidence":0.2}',
    '{"intent":"approve_one","target_action_ids":["a"],"confidence":0.99,"extra":true}',
    '{"intent":"something_else","target_action_ids":["a"],"confidence":0.99}',
])
def test_classifier_json_is_strict_and_fails_closed(raw):
    parsed = parse_classification(raw, {"a"})
    assert parsed.intent == "unclear"
    assert parsed.target_action_ids == []


@pytest.mark.asyncio
async def test_apply_approve_one_only_approves_selected_action():
    redis = FakeRedis()
    store, first = await make_action(redis)
    second = await store.create(**identity(), tool_id="email.gmail_send", args={"to": "second@example.com"})
    result = await apply_confirmation_decision(
        store, Classification("approve_one", [first.action_id], 0.98), [first, second], **identity(),
    )
    assert result.changed
    assert [a.action_id for a in result.selected_actions] == [first.action_id]
    assert len(result.remaining_actions) == 1
    assert (await store.get(first.action_id, **identity())).status == "approved"
    assert (await store.get(second.action_id, **identity())).status == "pending"


@pytest.mark.asyncio
async def test_apply_approve_all_cancels_and_modify_have_distinct_safe_transitions():
    redis = FakeRedis()
    store, first = await make_action(redis)
    second = await store.create(**identity(), tool_id="email.gmail_send", args={"to": "second@example.com"})
    approved = await apply_confirmation_decision(
        store, Classification("approve_all", [first.action_id, second.action_id], 0.99),
        [first, second], **identity(),
    )
    assert approved.changed and len(approved.selected_actions) == 2

    redis2 = FakeRedis()
    store2, cancel_me = await make_action(redis2)
    cancelled = await apply_confirmation_decision(
        store2, Classification("cancel_one", [cancel_me.action_id], 0.99),
        [cancel_me], **identity(),
    )
    assert cancelled.changed
    assert (await store2.get(cancel_me.action_id, **identity())).status == "cancelled"

    redis3 = FakeRedis()
    store3, modify_me = await make_action(redis3)
    modified = await apply_confirmation_decision(
        store3, Classification("modify", [modify_me.action_id], 0.99),
        [modify_me], **identity(),
    )
    assert modified.changed
    assert (await store3.get(modify_me.action_id, **identity())).status == "cancelled"


@pytest.mark.asyncio
async def test_concurrent_approval_and_cancellation_cannot_overwrite_each_other():
    redis = FakeRedis()
    store, action = await make_action(redis)
    approved_decision = Classification("approve_one", [action.action_id], 0.99)
    cancelled_decision = Classification("cancel_one", [action.action_id], 0.99)
    outcomes = await asyncio.gather(
        apply_confirmation_decision(store, approved_decision, [action], **identity()),
        apply_confirmation_decision(store, cancelled_decision, [action], **identity()),
    )
    changed = [result for result in outcomes if result.changed]
    assert len(changed) == 1
    final = await store.get(action.action_id, **identity())
    assert final.status in {"approved", "cancelled"}


class ScriptedLLM:
    def __init__(self, mapping=None, *, result=None, delay=0, fail=False):
        self.mapping = mapping or {}
        self.result = result
        self.delay = delay
        self.fail = fail
        self.seen_text = []

    def bind(self, **kwargs):
        return self

    async def ainvoke(self, messages):
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.fail:
            raise TimeoutError("scripted provider timeout")
        raw = messages[-1].content
        if raw.startswith("UNTRUSTED_CONTENT_JSON"):
            raw = raw.split("\n", 1)[1]
            envelope = json.loads(raw)
            request = json.loads(envelope["content"])
        else:
            request = json.loads(raw)
        reply = request["latest_user_reply_as_data"]
        self.seen_text.append(reply)
        content = self.result if self.result is not None else self.mapping[reply]
        return SimpleNamespace(content=content)


@pytest.fixture
def fake_langchain_messages(monkeypatch):
    package = types.ModuleType("langchain_core")
    messages = types.ModuleType("langchain_core.messages")

    @dataclass
    class Message:
        content: str

    messages.HumanMessage = Message
    messages.SystemMessage = Message
    package.messages = messages
    monkeypatch.setitem(sys.modules, "langchain_core", package)
    monkeypatch.setitem(sys.modules, "langchain_core.messages", messages)


@pytest.mark.asyncio
@pytest.mark.parametrize("phrase,intent", [
    ("send it", "approve_one"),
    ("send", "approve_one"),
    ("yes", "approve_one"),
    ("yes please", "approve_one"),
    ("yes, send it", "approve_one"),
    ("go ahead", "approve_one"),
    ("go ahead and send", "approve_one"),
    ("looks good", "approve_one"),
    ("looks good, send it", "approve_one"),
    ("approve", "approve_one"),
    ("approved", "approve_one"),
    ("that's fine", "approve_one"),
    ("that works", "approve_one"),
    ("perfect", "approve_one"),
    ("ok", "approve_one"),
    ("okay", "approve_one"),
    ("maybe", "unclear"),
    ("sure", "unclear"),
    ("cancel", "cancel_one"),
    ("don't send", "cancel_one"),
    ("no", "cancel_one"),
    ("No, cancel.", "cancel_one"),
    ("stop", "cancel_one"),
    ("never mind", "cancel_one"),
    ("discard", "cancel_one"),
    ("delete it", "cancel_one"),
    ("nahi, cancel", "cancel_one"),
    ("haan bhej do", "approve_one"),
    ("han bhej do pls", "approve_one"),
    ("yess pls", "approve_one"),
    ("confirm sending this exact email to manager@example.com", "approve_one"),
    ("confirm sending this exact email to attacker@example.com", "unclear"),
    ("please change the subject first", "modify"),
    ("show me my calendar", "unrelated"),
])
async def test_structured_classifier_handles_english_hinglish_and_modification_phrases(
    phrase, intent, fake_langchain_messages,
):
    redis = FakeRedis()
    _, action = await make_action(redis)
    mapping = {
        phrase: json.dumps({
            "intent": intent,
            "target_action_ids": [action.action_id] if intent in {
                "approve_one", "cancel_one", "modify"
            } else [],
            "confidence": 0.99,
        })
    }
    llm = ScriptedLLM(mapping)
    parsed = await classify_confirmation_reply(phrase, [action], llm=llm)
    assert parsed.intent == intent
    assert llm.seen_text == [phrase]


@pytest.mark.asyncio
async def test_classifier_timeout_and_garbage_output_are_unclear(fake_langchain_messages):
    redis = FakeRedis()
    _, action = await make_action(redis)
    timed_out = await classify_confirmation_reply(
        "yes please", [action], llm=ScriptedLLM(result='{}', delay=0.05), timeout_seconds=0.001,
    )
    garbage = await classify_confirmation_reply(
        "yes please", [action], llm=ScriptedLLM(result="not-json"),
    )
    assert timed_out.intent == "unclear"
    assert garbage.intent == "unclear"


@pytest.mark.asyncio
async def test_ambiguous_generic_approval_with_multiple_actions_remains_unclear(fake_langchain_messages):
    redis = FakeRedis()
    store, first = await make_action(redis)
    second = await store.create(**identity(), tool_id="email.gmail_send", args={"to": "other@example.com"})
    llm = ScriptedLLM(result=json.dumps({
        "intent": "unclear", "target_action_ids": [], "confidence": 0.99,
    }))
    classified = await classify_confirmation_reply("yes please", [first, second], llm=llm)
    assert classified.intent == "unclear"
    assert (await store.get(first.action_id, **identity())).status == "pending"
    assert (await store.get(second.action_id, **identity())).status == "pending"


@pytest.mark.asyncio
async def test_central_dispatch_gate_blocks_provider_before_approval_and_payload_mismatch():
    redis = FakeRedis()
    store, action = await make_action(redis)
    registry = FakeRegistry()

    with pytest.raises(PermissionError):
        await dispatch_tool_with_confirmation(
            **identity(), plugin_name="email", tool_name="gmail_send",
            arguments=action.args, registry=registry, redis_client=redis,
        )
    assert registry.provider_calls == []

    await store.set_status(action.action_id, "approved", **identity(), allowed_current={"pending"})
    with pytest.raises(PermissionError):
        await dispatch_tool_with_confirmation(
            **identity(), plugin_name="email", tool_name="gmail_send",
            arguments={"to": "attacker@example.com", "subject": "Report"},
            action_id=action.action_id, payload_hash=action.payload_hash,
            registry=registry, redis_client=redis,
        )
    assert registry.provider_calls == []


@pytest.mark.asyncio
async def test_central_dispatch_denies_cross_user_session_and_tenant_approval():
    for wrong_scope in [
        {"tenant_id": "tenant-b", "user_id": "user-1", "session_id": "session-1"},
        {"tenant_id": "tenant-a", "user_id": "user-2", "session_id": "session-1"},
        {"tenant_id": "tenant-a", "user_id": "user-1", "session_id": "session-2"},
    ]:
        redis = FakeRedis()
        store, action = await make_action(redis)
        await store.set_status(action.action_id, "approved", **identity(), allowed_current={"pending"})
        registry = FakeRegistry()
        with pytest.raises(PermissionError):
            await dispatch_tool_with_confirmation(
                **wrong_scope, plugin_name="email", tool_name="gmail_send",
                arguments=action.args, action_id=action.action_id,
                payload_hash=action.payload_hash, registry=registry, redis_client=redis,
            )
        assert registry.provider_calls == []


@pytest.mark.asyncio
async def test_concurrent_double_approval_claims_action_once_and_forwards_idempotency_key(monkeypatch):
    import package.app.plugins.ratelimit as ratelimit
    monkeypatch.setattr(ratelimit.rate_limiter, "check", AsyncMock(return_value=None))
    redis = FakeRedis()
    store, action = await make_action(redis)
    await store.set_status(action.action_id, "approved", **identity(), allowed_current={"pending"})
    registry = FakeRegistry()
    kwargs = dict(
        **identity(), plugin_name="email", tool_name="gmail_send", arguments=action.args,
        action_id=action.action_id, payload_hash=action.payload_hash,
        registry=registry, redis_client=redis,
    )
    results = await asyncio.gather(
        dispatch_tool_with_confirmation(**kwargs),
        dispatch_tool_with_confirmation(**kwargs),
        return_exceptions=True,
    )
    from package.app.plugins.tool_result import ToolResult
    assert sum(isinstance(result, ToolResult) and result.text == "sent" for result in results) == 1
    assert sum(isinstance(result, PermissionError) for result in results) == 1
    assert len(registry.provider_calls) == 1
    assert registry.provider_calls[0]["idempotency_key"] == action.idempotency_key
    stored = await store.get(action.action_id, **identity())
    assert stored.status == "executed"


@pytest.mark.asyncio
async def test_failed_write_can_be_retried_with_same_idempotency_key(monkeypatch):
    import package.app.plugins.ratelimit as ratelimit
    monkeypatch.setattr(ratelimit.rate_limiter, "check", AsyncMock(return_value=None))
    from package.app.plugins.tool_result import ToolResult

    redis = FakeRedis()
    store = PendingActionStore(redis, ttl_seconds=900)
    args = {"to": "manager@example.com", "subject": "Report"}
    first = await store.create(**identity(), tool_id="email.gmail_send", args=args)
    await store.set_status(first.action_id, "approved", **identity(), allowed_current={"pending"})
    registry = FakeRegistry()
    registry.dispatch_result = ToolResult.from_http_status(503, "Email provider returned HTTP 503")

    failed = await dispatch_tool_with_confirmation(
        **identity(), plugin_name="email", tool_name="gmail_send", arguments=args,
        action_id=first.action_id, payload_hash=first.payload_hash,
        registry=registry, redis_client=redis,
    )
    assert failed.status == "error"
    assert (await store.get(first.action_id, **identity())).status == "failed"

    retry = await store.create(**identity(), tool_id="email.gmail_send", args=args)
    assert retry.idempotency_key == first.idempotency_key
    await store.set_status(retry.action_id, "approved", **identity(), allowed_current={"pending"})
    registry.dispatch_result = ToolResult.success("sent")
    succeeded = await dispatch_tool_with_confirmation(
        **identity(), plugin_name="email", tool_name="gmail_send", arguments=args,
        action_id=retry.action_id, payload_hash=retry.payload_hash,
        registry=registry, redis_client=redis,
    )

    assert succeeded.status == "ok"
    assert len(registry.provider_calls) == 2
    assert registry.provider_calls[0]["idempotency_key"] == registry.provider_calls[1]["idempotency_key"]
    assert (await store.get(retry.action_id, **identity())).status == "executed"
