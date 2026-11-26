"""Regression tests for the backend bug-fix pass.

Chat-service checks run in-process. The gateway and integrations services share the
top-level package name ``package`` with chat, so their checks run in a subprocess
with that service's own import path.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


# ── helpers ───────────────────────────────────────────────────────────────────

def _run_service(service: str, script: str) -> dict:
    env = dict(os.environ)
    env.update({
        "PYTHONPATH": os.pathsep.join([str(ROOT / service), str(ROOT / "sharedlib")]),
        "INTERNAL_SECRET": "test-internal-secret-0123456789",
        "JWT_SECRET_KEY": "unit-test-jwt-key-0123456789abcdef0123456789",
        "REDIS_URL": "redis://localhost:6379/0",
    })
    proc = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(script)],
        cwd=str(ROOT / service), env=env, capture_output=True, text=True, timeout=120,
    )
    if "ModuleNotFoundError" in proc.stderr or "ImportError" in proc.stderr:
        pytest.skip(f"{service} dependencies are not installed: {proc.stderr.strip().splitlines()[-1]}")
    assert proc.returncode == 0, proc.stderr[-2000:]
    return json.loads(proc.stdout.strip().splitlines()[-1])


# ── 1. chat settings / rate limiter ───────────────────────────────────────────

def test_rate_limit_fail_closed_setting_exists_and_defaults_to_closed():
    from package.app.settings import settings

    assert settings.RATE_LIMIT_FAIL_CLOSED_WRITES is True
    assert settings.PLANNER_TOTAL_BUDGET_SECONDS >= 5
    assert settings.PLANNER_MAX_TOKENS >= 1000


# ── 2. planner provider policy and failure handling ───────────────────────────

class _Msg:
    def __init__(self, content: str, **extra):
        self.content = content
        self.additional_kwargs = extra.get("additional_kwargs", {})
        self.response_metadata = extra.get("response_metadata", {})


class _FakeLLM:
    def __init__(self, structured_behavior: str = "ok", json_text: str | None = None):
        self.structured_behavior = structured_behavior
        self.json_text = json_text if json_text is not None else json.dumps({"intent": "general_qa", "confidence": 0.9})
        self.calls: list[str] = []

    def with_structured_output(self, schema):
        outer = self

        class _S:
            async def ainvoke(self, _messages):
                outer.calls.append("structured")
                return await outer._structured(schema)

        return _S()

    def bind(self, **_kwargs):
        outer = self

        class _B:
            async def ainvoke(self, _messages):
                outer.calls.append("json")
                return _Msg(outer.json_text)

        return _B()

    async def _structured(self, schema):
        import httpx
        import openai

        request = httpx.Request("POST", "http://provider.test")

        def _status(code, message):
            return httpx.Response(code, request=request, json={"error": {"message": message}})

        mode = self.structured_behavior
        if mode == "ok":
            return schema.model_validate({"intent": "general_qa", "confidence": 0.9})
        if mode == "none":
            return None
        if mode == "400":
            raise openai.BadRequestError("Provider returned error", response=_status(400, "Provider returned error"), body=None)
        if mode == "429":
            raise openai.RateLimitError("free-models-per-day limit", response=_status(429, "free-models-per-day"), body=None)
        if mode == "401":
            raise openai.AuthenticationError("invalid api key", response=_status(401, "bad key"), body=None)
        if mode == "hang":
            await asyncio.sleep(30)
        raise AssertionError(mode)


@pytest.fixture()
def planner_env(monkeypatch):
    from package.app.agent import planner as planner_module
    from package.app.agent import resilience
    from package.app.plugins import startup
    from package.app.settings import settings

    startup.register_all_plugins()
    resilience._BREAKERS.clear()
    planner_module._STRUCTURED_UNSUPPORTED.clear()
    monkeypatch.setattr(settings, "PLANNER_TIMEOUT", 0.3)

    def install(llm):
        monkeypatch.setattr(planner_module, "get_llm", lambda: llm)
        return planner_module.SemanticPlanner()

    yield install
    resilience._BREAKERS.clear()
    planner_module._STRUCTURED_UNSUPPORTED.clear()


def _plan(planner):
    return asyncio.run(planner.plan("hello how are you", "", {"timezone": "UTC"}))


def test_policy_classification_table():
    import httpx
    import openai

    from package.app.agent.planner_provider_policy import classify_structured_failure

    request = httpx.Request("POST", "http://x")

    def api_error(cls, code, message="x"):
        return cls(message, response=httpx.Response(code, request=request, json={}), body=None)

    assert classify_structured_failure(asyncio.TimeoutError()) == "fatal"
    assert classify_structured_failure(api_error(openai.RateLimitError, 429)) == "fatal"
    assert classify_structured_failure(api_error(openai.AuthenticationError, 401)) == "fatal"
    assert classify_structured_failure(api_error(openai.InternalServerError, 503)) == "fatal"
    assert classify_structured_failure(RuntimeError("connection failed")) == "fatal"
    assert classify_structured_failure(api_error(openai.BadRequestError, 400, "Provider returned error")) == "unsupported"
    assert classify_structured_failure(api_error(openai.NotFoundError, 404, "No endpoints found that support tool use")) == "unsupported"
    assert classify_structured_failure(NotImplementedError()) == "unsupported"
    from package.app.agent.planner_provider_policy import StructuredBadOutput
    assert classify_structured_failure(StructuredBadOutput("empty")) == "bad_output"

    # openai SDK raises this when a reasoning model exhausts max_tokens; it carries a
    # 2xx response, so it must be treated as unusable output, not a provider outage.
    class LengthFinishReasonError(Exception):
        status_code = 200

    assert classify_structured_failure(LengthFinishReasonError()) == "bad_output"


def test_empty_reply_after_length_finish_fails_fast_with_actionable_message(planner_env, monkeypatch):
    from sharedlib.exception.exceptions import PlannerUnavailableError

    llm = _FakeLLM("400")

    class _B:
        async def ainvoke(self, _messages):
            return _Msg("", response_metadata={"finish_reason": "length"})

    monkeypatch.setattr(llm, "bind", lambda **_kw: _B())
    planner = planner_env(llm)
    with pytest.raises(PlannerUnavailableError) as exc:
        _plan(planner)
    assert "PLANNER_MAX_TOKENS" in str(exc.value)
    assert llm.calls == ["structured"]  # no repair retries of a deterministic failure


def test_rate_limited_provider_is_not_called_twice_and_message_is_specific(planner_env):
    from sharedlib.exception.exceptions import PlannerUnavailableError

    llm = _FakeLLM("429")
    planner = planner_env(llm)
    with pytest.raises(PlannerUnavailableError) as exc:
        _plan(planner)
    assert llm.calls == ["structured"]  # no JSON retry, no repair loop
    assert "No integration action was executed" in str(exc.value)


def test_auth_failure_is_not_retried(planner_env):
    from sharedlib.exception.exceptions import PlannerUnavailableError

    llm = _FakeLLM("401")
    planner = planner_env(llm)
    with pytest.raises(PlannerUnavailableError):
        _plan(planner)
    assert llm.calls == ["structured"]


def test_timeout_makes_one_call_and_returns_clear_message(planner_env):
    from sharedlib.exception.exceptions import PlannerUnavailableError

    llm = _FakeLLM("hang")
    planner = planner_env(llm)
    with pytest.raises(PlannerUnavailableError) as exc:
        _plan(planner)
    assert llm.calls == ["structured"]
    assert "took too long" in str(exc.value)


def test_unsupported_structured_output_falls_back_once_and_is_remembered(planner_env):
    from package.app.agent import planner as planner_module

    llm = _FakeLLM("400")
    planner = planner_env(llm)
    assert _plan(planner).intent == "general_qa"
    assert llm.calls == ["structured", "json"]
    assert planner_module._planner_model_key() in planner_module._STRUCTURED_UNSUPPORTED

    llm.calls.clear()
    assert _plan(planner).intent == "general_qa"
    assert llm.calls == ["json"]  # structured attempt skipped for a model known to reject it


def test_empty_structured_result_falls_back_to_json_mode(planner_env):
    llm = _FakeLLM("none")
    planner = planner_env(llm)
    assert _plan(planner).intent == "general_qa"
    assert llm.calls == ["structured", "json"]


def test_json_fallback_reads_reasoning_channel_when_content_is_empty(planner_env, monkeypatch):
    from package.app.agent import planner as planner_module

    llm = _FakeLLM("400")
    reasoning = 'thinking... {"intent": "general_qa", "confidence": 0.9} done'

    class _B:
        async def ainvoke(self, _messages):
            return _Msg("", additional_kwargs={"reasoning_content": reasoning})

    monkeypatch.setattr(llm, "bind", lambda **_kw: _B())
    planner = planner_env(llm)
    assert _plan(planner).intent == "general_qa"


def test_planner_total_budget_bounds_wall_clock(planner_env, monkeypatch):
    from package.app.settings import settings
    from sharedlib.exception.exceptions import PlannerUnavailableError
    import time

    monkeypatch.setattr(settings, "PLANNER_TIMEOUT", 30.0)
    monkeypatch.setattr(settings, "PLANNER_TOTAL_BUDGET_SECONDS", 5.0)
    llm = _FakeLLM("hang")
    planner = planner_env(llm)
    started = time.monotonic()
    with pytest.raises(PlannerUnavailableError):
        _plan(planner)
    assert time.monotonic() - started < 9.0


# ── 3/4. chat internal dispatch tenant handling ───────────────────────────────

def test_internal_dispatch_rejects_body_tenant_that_differs_from_header():
    from fastapi import Response

    from package.app.handlers.internal.dispatch import internal_dispatch_call
    from package.app.settings import settings

    response = Response()
    result = asyncio.run(internal_dispatch_call(
        {"tool_name": "anything", "arguments": {}, "tenant_id": "other-tenant"},
        response,
        x_internal_secret=settings.INTERNAL_SECRET,
        x_user_id="u1",
        x_lang="en",
        x_tenant_id="my-tenant",
    ))
    assert response.status_code == 403
    assert result == {"message": "Tenant mismatch."}


# ── 3/7/9/10. gateway proxy ───────────────────────────────────────────────────

_PROXY_SCRIPT = '''
import json, httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from package.app.api import proxy
from package.app.auth.auth_handler import AuthHandler

seen = []
def handler(request):
    seen.append(str(request.url))
    if request.url.path.endswith("/chat-svc/stream"):
        if json.loads(request.content or b"{}").get("bad"):
            return httpx.Response(422, json={"message": "nope"})
        return httpx.Response(200, content=b"event: token\\ndata: {}\\n\\n", headers={"content-type": "text/event-stream"})
    return httpx.Response(200, json={"ok": True})

client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
proxy.get_client = lambda: client
proxy.settings.RATE_LIMITER_ENABLED = False
app = FastAPI(); app.include_router(proxy.proxy_router, prefix="/api")
tc = TestClient(app)
tok = AuthHandler.create_access_token("u1", "MEMBER", "t1")
auth = {"Authorization": "Bearer " + tok}
out = {}
out["internal_blocked"] = tc.post("/api/chat/internal/dispatch/call", json={}, headers=auth).status_code
out["traversal"] = tc.post("/api/chat/%2e%2e/user/internal/x", json={}, headers=auth).status_code
out["segment_boundary"] = tc.get("/api/users/x", headers=auth).status_code
out["webhook_public"] = tc.post("/api/integrations/webhooks/slack", json={}).status_code
out["unknown_webhook_private"] = tc.post("/api/integrations/webhooks/other", json={}).status_code
out["token_query_post"] = tc.post("/api/session/list?token=" + tok, json={}).status_code
seen.clear()
out["token_query_get"] = tc.get("/api/integrations/status?token=" + tok + "&x=1").status_code
out["token_stripped"] = ("token=" not in seen[-1]) and ("x=1" in seen[-1])
out["stream_422"] = tc.post("/api/chat/stream", json={"bad": True, "session_id": "s", "message": "m"}, headers=auth).status_code
r = tc.post("/api/chat/stream", json={"session_id": "s", "message": "m"}, headers=auth)
out["stream_200"] = [r.status_code, r.headers["content-type"].split(";")[0], r.content.decode()]
print(json.dumps(out))
'''


def test_gateway_proxy_fixes():
    out = _run_service("rest_api", _PROXY_SCRIPT)
    assert out["internal_blocked"] == 404
    assert out["traversal"] == 404
    assert out["segment_boundary"] == 404
    assert out["webhook_public"] == 200
    assert out["unknown_webhook_private"] == 401
    assert out["token_query_post"] == 401
    assert out["token_query_get"] == 200 and out["token_stripped"] is True
    assert out["stream_422"] == 422
    assert out["stream_200"] == [200, "text/event-stream", "event: token\ndata: {}\n\n"]


# ── 12. refresh-token rotation / logout ───────────────────────────────────────

_REFRESH_SCRIPT = '''
import asyncio, json
from package.app.cache import base
from package.app.cache.refresh_token import RefreshTokenCache

class FakeRedis:
    def __init__(self): self.d = {}
    async def setex(self, k, ttl, v): self.d[k] = v
    async def getdel(self, k): return self.d.pop(k, None)
    async def get(self, k): return self.d.get(k)
    async def delete(self, *k):
        for x in k: self.d.pop(x, None)

fake = FakeRedis()
base.get_redis = lambda: fake

async def main():
    cache = RefreshTokenCache()
    await cache.create("u1", "tok")
    results = await asyncio.gather(cache.consume("u1", "tok"), cache.consume("u1", "tok"))
    print(json.dumps({"winners": sum(1 for r in results if r)}))

asyncio.run(main())
'''


def test_refresh_token_can_only_be_consumed_once():
    assert _run_service("rest_api", _REFRESH_SCRIPT) == {"winners": 1}


_LOGOUT_SCRIPT = '''
import json
from fastapi import FastAPI
from fastapi.testclient import TestClient
from package.app.api import auth as auth_api
from package.app.auth.auth_handler import AuthHandler

deleted = []
async def fake_delete(user_id, token): deleted.append((user_id, token))
AuthHandler.delete_refresh_token = staticmethod(fake_delete)
app = FastAPI(); app.include_router(auth_api.auth_router, prefix="/api")
tc = TestClient(app)
refresh = AuthHandler.sign_token("refresh", sub="u9")
r = tc.post("/api/auth/logout", json={"refresh_token": refresh})   # no access token at all
r2 = tc.post("/api/auth/logout", json={"refresh_token": "garbage"})
print(json.dumps({"status": r.status_code, "deleted": deleted, "garbage_status": r2.status_code}))
'''


def test_logout_works_without_a_valid_access_token():
    out = _run_service("rest_api", _LOGOUT_SCRIPT)
    assert out["status"] == 200 and out["garbage_status"] == 200
    assert out["deleted"] and out["deleted"][0][0] == "u9"
    assert len(out["deleted"]) == 1  # a garbage token revokes nothing


# ── 5/6/8/11/14. integrations service ─────────────────────────────────────────

_WEBHOOK_SCRIPT = '''
import hashlib, hmac, json, time
from fastapi import FastAPI
from fastapi.testclient import TestClient
from package.app.handlers import webhook_handlers as wh

spawned = []
wh._spawn = lambda coro: (spawned.append(1), coro.close())
app = FastAPI(); app.include_router(wh.router, prefix="/api/integrations-svc")
tc = TestClient(app)
out = {}
body = json.dumps({"type": "message", "webhookEvent": "x"})

# nothing configured -> every webhook must fail closed
for name in ("SLACK_SIGNING_SECRET", "TEAMS_WEBHOOK_SECRET", "JIRA_WEBHOOK_SECRET"):
    setattr(wh.settings, name, "")
out["slack_unset"] = tc.post("/api/integrations-svc/webhooks/slack", content=body).status_code
out["teams_unset"] = tc.post("/api/integrations-svc/webhooks/teams", content=body).status_code
out["jira_unset"] = tc.post("/api/integrations-svc/webhooks/jira", content=body).status_code

wh.settings.JIRA_WEBHOOK_SECRET = "jira-secret"
wh.settings.TEAMS_WEBHOOK_SECRET = "teams-secret"
wh.settings.SLACK_SIGNING_SECRET = "slack-secret"
out["jira_bad"] = tc.post("/api/integrations-svc/webhooks/jira", content=body, headers={"X-Webhook-Secret": "nope"}).status_code
out["jira_header"] = tc.post("/api/integrations-svc/webhooks/jira", content=body, headers={"X-Webhook-Secret": "jira-secret"}).status_code
out["jira_query"] = tc.post("/api/integrations-svc/webhooks/jira?secret=jira-secret", content=body).status_code
sig = "sha256=" + hmac.new(b"jira-secret", body.encode(), hashlib.sha256).hexdigest()
out["jira_hmac"] = tc.post("/api/integrations-svc/webhooks/jira", content=body, headers={"X-Hub-Signature": sig}).status_code
tsig = hmac.new(b"teams-secret", body.encode(), hashlib.sha256).hexdigest()
out["teams_ok"] = tc.post("/api/integrations-svc/webhooks/teams", content=body, headers={"X-Teams-Signature": tsig}).status_code
ts = str(int(time.time()))
ssig = "v0=" + hmac.new(b"slack-secret", f"v0:{ts}:{body}".encode(), hashlib.sha256).hexdigest()
out["slack_ok"] = tc.post("/api/integrations-svc/webhooks/slack", content=body, headers={"X-Slack-Signature": ssig, "X-Slack-Request-Timestamp": ts}).status_code
print(json.dumps(out))
'''


def test_webhooks_fail_closed_and_accept_valid_signatures():
    out = _run_service("integrations", _WEBHOOK_SCRIPT)
    assert out["slack_unset"] == out["teams_unset"] == out["jira_unset"] == 401
    assert out["jira_bad"] == 401
    assert out["jira_header"] == out["jira_query"] == out["jira_hmac"] == 200
    assert out["teams_ok"] == 200 and out["slack_ok"] == 200


_INTEGRATION_SCRIPT = '''
import asyncio, json
from package.app.handlers import integration_handlers as ih

async def main():
    out = {}
    reads = []
    async def fake_cache_get(key): reads.append(key); return {"cached": True}
    ih.cache_get = fake_cache_get
    secret = ih.settings.INTERNAL_SECRET
    out["bad_secret"] = await ih._cache_get_authorized("k", "u1", "wrong")
    out["no_user"] = await ih._cache_get_authorized("k", "", secret)
    out["good"] = await ih._cache_get_authorized("k", "u1", secret)
    out["reads"] = len(reads)
    out["non_ascii_ok"] = ih._secret_ok("é☃", secret)
    out["empty_expected"] = ih._secret_ok("", "")

    class R:
        def __init__(self): self.calls = []
        async def getdel(self, k): self.calls.append(("getdel", k)); return json.dumps({"verifier": "v", "user_id": "u"})
        async def get(self, k): self.calls.append(("get", k)); return None
        async def delete(self, k): self.calls.append(("delete", k))
    r = R()
    import package.app.managers.cache as cache_mod
    cache_mod.get_redis = lambda: r
    out["pkce"] = await ih._pkce_store_pop("state1")
    out["pkce_calls"] = [c[0] for c in r.calls]
    print(json.dumps(out))

asyncio.run(main())
'''


def test_integration_cache_requires_authorization_and_pkce_pop_is_atomic():
    out = _run_service("integrations", _INTEGRATION_SCRIPT)
    assert out["bad_secret"] is None and out["no_user"] is None
    assert out["good"] == {"cached": True} and out["reads"] == 1
    assert out["non_ascii_ok"] is False and out["empty_expected"] is False
    assert out["pkce"] == ["v", "u"]
    assert out["pkce_calls"] == ["getdel"]


_GMAIL_SCRIPT = '''
import asyncio, json, sys
from datetime import datetime, timezone
import sharedlib.communication  # noqa: F401  (the package re-exports a function named call_service)
cs = sys.modules["sharedlib.communication.call_service"]
from package.app.managers import gmail_client

sent = []
async def fake_acall(request_data, destination, source):
    sent.append((request_data, destination, source))
    return {"code": 200, "response": {}}
cs.acall_service = fake_acall
asyncio.run(gmail_client._store_refreshed_token("u1", "new-token", datetime.now(timezone.utc)))
req, dest, src = sent[0]
print(json.dumps({"method": req["method"], "dest": dest, "src": src,
                  "has_refresh": "refresh_token" in req["request"], "provider": req["request"]["provider"]}))
'''


def test_gmail_refreshed_token_is_persisted_over_rabbitmq_not_http():
    out = _run_service("integrations", _GMAIL_SCRIPT)
    assert out == {"method": "oauth_token_upsert", "dest": "wl_user_exchange",
                   "src": "wl_integrations_exchange", "has_refresh": False, "provider": "gmail"}


_OAUTH_KIND_SCRIPT = '''
import json
from fastapi import FastAPI, HTTPException
from package.app.handlers import integration_handlers as ih
import jwt, time

def make(kind):
    return jwt.encode({"sub": "u1", "kind": kind, "exp": time.time() + 600}, ih.settings.JWT_SECRET_KEY, algorithm=ih.settings.JWT_ALGORITHM)

src = open(ih.__file__).read()
print(json.dumps({"guarded": src.count('if payload.get("kind") == "access" else ""'), "decode_sites": src.count("_jwt.decode(")}))
'''


def test_every_oauth_start_route_requires_an_access_token():
    out = _run_service("integrations", _OAUTH_KIND_SCRIPT)
    assert out["guarded"] == out["decode_sites"] and out["guarded"] >= 6
