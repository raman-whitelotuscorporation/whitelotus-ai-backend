from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import Response

from package.app.plugins import ratelimit
from package.app.settings import settings as chat_settings
from package.app.handlers.internal import dispatch as dispatch_module


ROOT = Path(__file__).resolve().parents[2]


def _run_service_script(service: str, source: str) -> None:
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        (str(ROOT / service), str(ROOT / "sharedlib"))
    )
    # Isolate unavailable service-to-service runtime dependencies while exercising
    # the targeted gateway/integration code.
    if service == "rest_api":
        preamble = r'''import sys, types
import package.app
api_package = types.ModuleType("package.app.api")
api_package.__path__ = [str(__import__("pathlib").Path.cwd() / "rest_api/package/app/api")]
sys.modules["package.app.api"] = api_package
call_service = types.ModuleType("package.app.api.call_service")
call_service.acall_service = None
sys.modules["package.app.api.call_service"] = call_service
auth_package = types.ModuleType("package.app.auth")
auth_package.__path__ = [str(__import__("pathlib").Path.cwd() / "rest_api/package/app/auth")]
sys.modules["package.app.auth"] = auth_package
auth_handler = types.ModuleType("package.app.auth.auth_handler")
class AuthHandler:
    @staticmethod
    def decode_access(token): return None
auth_handler.AuthHandler = AuthHandler
sys.modules["package.app.auth.auth_handler"] = auth_handler
'''
    elif service == "integrations":
        preamble = r'''import sys, types
jose = types.ModuleType("jose")
jwt_module = types.ModuleType("jose.jwt")
def _decode(token, *args, **kwargs):
    raise ValueError("JWT decoding not configured in regression isolation")
jwt_module.decode = _decode
jose.jwt = jwt_module
sys.modules["jose"] = jose
sys.modules["jose.jwt"] = jwt_module
jose_exceptions = types.ModuleType("jose.exceptions")
class JWTError(Exception): pass
jose_exceptions.JWTError = JWTError
sys.modules["jose.exceptions"] = jose_exceptions
communication = types.ModuleType("sharedlib.communication")
communication.__path__ = []
sys.modules["sharedlib.communication"] = communication
call_service = types.ModuleType("sharedlib.communication.call_service")
call_service.acall_service = None
sys.modules["sharedlib.communication.call_service"] = call_service
redis_package = types.ModuleType("redis")
redis_asyncio = types.ModuleType("redis.asyncio")
redis_asyncio.from_url = lambda *args, **kwargs: None
redis_package.asyncio = redis_asyncio
sys.modules["redis"] = redis_package
sys.modules["redis.asyncio"] = redis_asyncio
'''
    else:
        preamble = ""
    source = preamble + "\n" + source
    result = subprocess.run(
        [sys.executable, "-c", source],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, (
        f"service script failed ({service})\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )


@pytest.mark.asyncio
async def test_bug01_redis_failure_blocks_writes_but_reads_fail_open(monkeypatch):
    monkeypatch.setattr(chat_settings, "RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(chat_settings, "RATE_LIMIT_FAIL_CLOSED_WRITES", True)

    def redis_down():
        raise RuntimeError("redis unavailable")

    monkeypatch.setattr(ratelimit, "_get_redis", redis_down)
    limiter = ratelimit.RateLimiter()
    # Read tools remain available when Redis is down.
    await limiter.check("u", "p", "read", tenant_id="t", is_write=False)
    # Write tools fail closed using the intended permission error, not AttributeError.
    with pytest.raises(PermissionError, match="rate limiting"):
        await limiter.check("u", "p", "write", tenant_id="t", is_write=True)


def test_bug02_planner_falls_back_only_for_explicit_unsupported_output():
    source = (ROOT / "chat/package/app/agent/planner.py").read_text()
    assert "if not is_structured_output_unsupported(structured_exc):\n                    raise" in source
    assert 'logger.error("semantic planner timed out timeout_seconds=%s", timeout_s)\n            raise' in source



def test_bug03_proxy_blocks_internal_paths_and_enforces_segment_boundaries():
    _run_service_script(
        "rest_api",
        r'''
import asyncio
from starlette.requests import Request
from package.app.api import proxy as p

assert p._resolve("/user") is not None
assert p._resolve("/user/profile") is not None
assert p._resolve("/users") is None
assert p._resolve("/chatty/stream") is None
assert p._is_internal_path("/chat/internal/dispatch")
assert p._is_internal_path("/user/internal/oauth/token")

scope = {"type": "http", "method": "POST", "path": "/chat/internal/dispatch",
         "raw_path": b"/chat/internal/dispatch", "query_string": b"",
         "headers": [], "scheme": "http", "http_version": "1.1",
         "server": ("test", 80), "client": ("test", 1)}
response = asyncio.run(p.proxy("chat/internal/dispatch", Request(scope)))
assert response.status_code == 404
''',
    )


@pytest.mark.asyncio
async def test_bug04_internal_dispatch_uses_tenant_header_not_body(monkeypatch):
    called = {}

    async def fake_dispatch(**kwargs):
        called.update(kwargs)
        return "ok"

    monkeypatch.setattr(dispatch_module, "dispatch_tool_with_confirmation", fake_dispatch)
    response = Response()
    result = await dispatch_module.internal_dispatch_call(
        body={"tool_name": "read_data", "arguments": {}, "tenant_id": "attacker-tenant"},
        response=response,
        x_internal_secret=chat_settings.INTERNAL_SECRET,
        x_user_id="user-1",
        x_tenant_id="trusted-tenant",
    )
    assert result == {"result": "ok", "is_error": False}
    assert called["tenant_id"] == "trusted-tenant"


def test_bug05_webhooks_fail_closed_when_provider_secrets_are_missing():
    _run_service_script(
        "integrations",
        r'''
import asyncio
from fastapi import HTTPException
from package.app.handlers import webhook_handlers as w
w.settings.SLACK_SIGNING_SECRET = ""
w.settings.TEAMS_WEBHOOK_SECRET = ""
w.settings.JIRA_WEBHOOK_SECRET = ""
assert w._verify_slack(b"{}", "", "0") is False
assert w._verify_teams(b"{}", "") is False
try:
    asyncio.run(w.jira_webhook(request=object(), x_atlassian_token="", webhook_token=""))
except HTTPException as exc:
    assert exc.status_code == 401
else:
    raise AssertionError("Jira webhook accepted a missing shared secret")
''',
    )


def test_bug06_cache_reads_require_auth_and_cache_keys_include_tenant():
    _run_service_script(
        "integrations",
        r'''
import asyncio
from unittest.mock import AsyncMock
from fastapi import HTTPException
from package.app.handlers import integration_handlers as h

async def run():
    h.settings.INTERNAL_SECRET = "trusted-secret"
    for handler, extra in (
        (h.jira_projects, {}),
        (h.slack_channels, {}),
        (h.teams_list_teams, {}),
    ):
        h.cache_get = AsyncMock(return_value={"another_user": True})
        try:
            await handler(x_user_id="victim", x_internal_secret="bad-secret", **extra)
        except HTTPException as exc:
            assert exc.status_code == 401
        else:
            raise AssertionError("unauthorized integration cache request succeeded")
        assert h.cache_get.await_count == 0

    h._resolve_token = AsyncMock(return_value="provider-token")
    h.cache_get = AsyncMock(return_value=None)
    h.cache_set = AsyncMock()
    h.slack_client.list_channels = AsyncMock(return_value=[])
    await h.slack_channels(x_user_id="user-1", x_internal_secret="trusted-secret", x_tenant_id="tenant-a")
    h.cache_get.assert_awaited_once_with("slack:channels:tenant-a:user-1")
    assert "{x_tenant_id" in open(h.__file__, encoding="utf-8").read() or "x_tenant_id" in open(h.__file__, encoding="utf-8").read()

asyncio.run(run())
''',
    )


def test_bug07_query_jwt_is_oauth_start_only_and_not_forwarded_upstream():
    _run_service_script(
        "rest_api",
        r'''
import asyncio
from starlette.requests import Request
from starlette.responses import JSONResponse
from package.app.api import proxy as p

class Upstream:
    status_code = 200
    content = b'{"ok":true}'
    headers = {}
    is_redirect = False
    text = '{"ok":true}'
    def json(self): return {"ok": True}

class Client:
    def __init__(self): self.call = None
    async def request(self, method, url, **kwargs):
        self.call = (method, url, kwargs)
        return Upstream()

client = Client()
p.get_client = lambda: client
p.AuthHandler.decode_access = lambda token: {"sub":"user-1", "role":"MEMBER", "tenant_id":"tenant-1"} if token == "good-jwt" else None

async def receive():
    return {"type":"http.request", "body":b"", "more_body":False}

def make_request(path, query):
    return Request({"type":"http", "method":"GET", "path":path,
        "raw_path":path.encode(), "query_string":query,
        "headers":[], "scheme":"http", "http_version":"1.1",
        "server":("test",80), "client":("test",1)}, receive)

async def run():
    bad = await p.proxy("user/profile", make_request("/user/profile", b"token=leaked"))
    assert bad.status_code == 400
    assert client.call is None
    result = await p.proxy("integrations/jira/auth", make_request("/integrations/jira/auth", b"token=good-jwt&state=abc"))
    assert result.status_code == 200
    _, url, kwargs = client.call
    assert "token=" not in url
    assert "state=abc" in url
    assert kwargs["headers"]["x-user-id"] == "user-1"

asyncio.run(run())
''',
    )


def test_bug08_gmail_refreshed_token_uses_rabbitmq_and_healthcheck_is_process_based():
    _run_service_script(
        "integrations",
        r'''
import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock
import sharedlib.communication.call_service as service_call
from package.app.managers import gmail_client

async def run():
    service_call.acall_service = AsyncMock(return_value={"code":200})
    await gmail_client._store_refreshed_token("user-1", "access-token", datetime.now(timezone.utc))
    kwargs = service_call.acall_service.await_args.kwargs
    assert kwargs["request_data"]["method"] == "oauth_token_upsert"
    assert kwargs["destination"] == "wl_user_exchange"
    assert kwargs["source"] == "wl_integrations_exchange"
    assert kwargs["request_data"]["request"]["provider"] == "gmail"

asyncio.run(run())
''',
    )
    dockerfile = (ROOT / "user/Dockerfile").read_text()
    assert "grep -q python /proc/*/cmdline" in dockerfile
    assert "localhost:8005/api/user-svc/ping" not in dockerfile


def test_bug09_webhook_routes_are_public_but_other_routes_are_not():
    _run_service_script(
        "rest_api",
        r'''
import asyncio
from starlette.requests import Request
from package.app.api import proxy as p

class Upstream:
    status_code=200; content=b'{"ok":true}'; headers={}; is_redirect=False; text='{"ok":true}'
    def json(self): return {"ok":True}
class Client:
    def __init__(self): self.calls=[]
    async def request(self, method, url, **kwargs): self.calls.append((url,kwargs)); return Upstream()
client=Client(); p.get_client=lambda:client
async def receive(): return {"type":"http.request","body":b"","more_body":False}
def req(path):
    return Request({"type":"http","method":"POST","path":path,"raw_path":path.encode(),"query_string":b"",
       "headers":[],"scheme":"http","http_version":"1.1","server":("test",80),"client":("test",1)},receive)
async def run():
    response=await p.proxy("integrations/webhooks/slack",req("/integrations/webhooks/slack"))
    assert response.status_code==200
    assert len(client.calls)==1
    client.calls.clear()
    response=await p.proxy("integrations/slack/channels",req("/integrations/slack/channels"))
    assert response.status_code==401
    assert not client.calls
asyncio.run(run())
''',
    )


def test_bug10_stream_status_is_preserved_errors_are_json_and_sse_bytes_passthrough():
    _run_service_script(
        "rest_api",
        r'''
import asyncio, json
import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from package.app.api import proxy as p

class Upstream:
    def __init__(self, status, body=b''):
        self.status_code=status; self.body=body; self.closed=False
    async def aiter_bytes(self):
        if self.body: yield self.body
        if self.status_code==201:
            yield b"event: token\ndata: {\"text\":\"hi\"}\n\n"
    async def aread(self): return self.body
    async def aclose(self): self.closed=True
class Client:
    def __init__(self): self.next=None
    def build_request(self, *args, **kwargs): return (args,kwargs)
    async def send(self, *args, **kwargs):
        if isinstance(self.next, Exception): raise self.next
        return self.next
client=Client(); p.get_client=lambda:client
p.AuthHandler.decode_access=lambda token:{"sub":"u","role":"MEMBER","tenant_id":"t"}
async def okay(*args,**kwargs): return True,0
p._check_rate_limit=okay
async def receive(): return {"type":"http.request","body":b'{"session_id":"s","message":"hello"}',"more_body":False}
def req():
    return Request({"type":"http","method":"POST","path":"/chat/stream","raw_path":b"/chat/stream","query_string":b"",
       "headers":[(b"authorization",b"Bearer valid"),(b"content-type",b"application/json")],"scheme":"http","http_version":"1.1",
       "server":("test",80),"client":("test",1)},receive)
async def run():
    expected=b"event: token\ndata: {\"text\":\"hi\"}\n\n"
    client.next=Upstream(201)
    response=await p.proxy("chat/stream",req())
    assert isinstance(response,StreamingResponse) and response.status_code==201
    chunks=[chunk async for chunk in response.body_iterator]
    assert b"".join(chunks)==expected

    client.next=Upstream(429,b'{"error":"too many"}')
    response=await p.proxy("chat/stream",req())
    assert isinstance(response,JSONResponse) and response.status_code==429
    assert json.loads(response.body)=={"error":"too many"}

    client.next=httpx.ConnectError("offline")
    response=await p.proxy("chat/stream",req())
    assert response.status_code==503
asyncio.run(run())
''',
    )
