"""Regression tests for the loop-safe pooled HTTP client manager."""
from __future__ import annotations

import asyncio
import json
import threading
from urllib.parse import parse_qs

import httpx

from sharedlib import http_client as pooled

_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _install_mock_transport(monkeypatch, handler, counter=None):
    def factory(*args, **kwargs):
        if counter is not None:
            counter["created"] += 1
        kwargs["transport"] = httpx.MockTransport(handler)
        return _REAL_ASYNC_CLIENT(*args, **kwargs)

    monkeypatch.setattr(pooled.httpx, "AsyncClient", factory)


def test_many_requests_construct_one_client(monkeypatch):
    async def scenario():
        counts = {"created": 0}
        _install_mock_transport(
            monkeypatch,
            lambda request: httpx.Response(200, json={"ok": True}, request=request),
            counts,
        )
        manager = pooled.HTTPClientManager()
        for _ in range(12):
            async with pooled.pooled_request_client(manager, timeout=2.5) as client:
                response = await client.get("https://unit.test/ping")
                assert response.status_code == 200 and response.json() == {"ok": True}
        assert counts["created"] == 1
        await manager.close()

    asyncio.run(scenario())


def test_cookies_and_identity_headers_do_not_leak_between_users(monkeypatch):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            200,
            headers={"Set-Cookie": "session=alice-secret; Path=/"},
            json={"ok": True},
            request=request,
        )

    async def scenario():
        _install_mock_transport(monkeypatch, handler)
        manager = pooled.HTTPClientManager()
        async with pooled.pooled_request_client(manager, timeout=3.0) as client:
            await client.get(
                "https://unit.test/resource",
                headers={
                    "Authorization": "Bearer alice-token",
                    "X-User-Id": "alice",
                    "X-Tenant-Id": "tenant-a",
                    "X-Internal-Secret": "alice-internal-secret",
                },
            )
        async with pooled.pooled_request_client(manager, timeout=3.0) as client:
            await client.get("https://unit.test/resource")

        assert requests[0].headers["authorization"] == "Bearer alice-token"
        assert requests[0].headers["x-user-id"] == "alice"
        assert requests[0].headers["x-tenant-id"] == "tenant-a"
        assert requests[0].headers["x-internal-secret"] == "alice-internal-secret"
        for header in ("authorization", "x-user-id", "x-tenant-id", "x-internal-secret", "cookie"):
            assert header not in requests[1].headers
        assert not ("authorization" in manager._clients[next(iter(manager._clients))].headers)
        await manager.close()

    asyncio.run(scenario())


def test_each_running_loop_gets_its_own_client_and_close_all_closes_everything():
    async def scenario():
        manager = pooled.HTTPClientManager()
        manager2 = pooled.HTTPClientManager()
        client1 = await manager.get_client()
        client3 = await manager2.get_client()
        loop2 = asyncio.new_event_loop()
        started = threading.Event()

        def run_loop():
            asyncio.set_event_loop(loop2)
            started.set()
            loop2.run_forever()
            loop2.close()

        thread = threading.Thread(target=run_loop, daemon=True)
        thread.start()
        try:
            assert started.wait(3)
            client2 = await asyncio.wrap_future(
                asyncio.run_coroutine_threadsafe(manager.get_client(), loop2)
            )
            assert client2 is not client1
            await pooled.close_all()
            assert client1.is_closed
            assert client2.is_closed
            assert client3.is_closed
        finally:
            if loop2.is_running():
                loop2.call_soon_threadsafe(loop2.stop)
            thread.join(timeout=3)

    asyncio.run(scenario())


def test_per_request_timeout_is_forwarded_to_httpx(monkeypatch):
    observed = []

    def handler(request):
        observed.append(request.extensions.get("timeout"))
        return httpx.Response(200, json={"timeout": True}, request=request)

    async def scenario():
        _install_mock_transport(monkeypatch, handler)
        manager = pooled.HTTPClientManager()
        async with pooled.pooled_request_client(manager, timeout=3.25) as client:
            result = await client.get("https://unit.test/slow")
        assert result.json() == {"timeout": True}
        assert observed == [{"connect": 3.25, "read": 3.25, "write": 3.25, "pool": 3.25}]
        await manager.close()

    asyncio.run(scenario())


def test_request_and_response_contract_is_preserved(monkeypatch):
    observed = []

    def handler(request):
        observed.append(request)
        return httpx.Response(201, json={"id": "created-1", "status": "ok"}, request=request)

    async def scenario():
        _install_mock_transport(monkeypatch, handler)
        manager = pooled.HTTPClientManager()
        async with pooled.pooled_request_client(manager, timeout=7.0) as client:
            response = await client.post(
                "https://unit.test/items",
                params={"page": 2, "active": "true"},
                json={"name": "unchanged", "count": 3},
                headers={"X-User-Id": "user-1", "Authorization": "Bearer per-request"},
            )
        assert response.status_code == 201
        assert response.json() == {"id": "created-1", "status": "ok"}
        request = observed[0]
        assert request.method == "POST"
        assert request.url.path == "/items"
        assert parse_qs(request.url.query.decode()) == {"page": ["2"], "active": ["true"]}
        assert json.loads(request.content) == {"name": "unchanged", "count": 3}
        assert request.headers["x-user-id"] == "user-1"
        assert request.headers["authorization"] == "Bearer per-request"
        assert request.extensions["timeout"] == {"connect": 7.0, "read": 7.0, "write": 7.0, "pool": 7.0}
        await manager.close()

    asyncio.run(scenario())


def test_pool_defaults_do_not_contain_identity_headers():
    async def scenario():
        manager = pooled.HTTPClientManager()
        client = await manager.get_client()
        for header in ("Authorization", "X-User-Id", "X-Tenant-Id", "X-Internal-Secret"):
            assert header not in client.headers
        assert client.follow_redirects is False
        assert client.timeout.as_dict() == {
            "connect": None, "read": None, "write": None, "pool": None
        }
        await manager.close()

    asyncio.run(scenario())


def test_shared_call_helper_preserves_call_site_request_response(monkeypatch):
    observed = []

    def handler(request):
        observed.append(request)
        return httpx.Response(202, json={"accepted": True, "request_id": "r-17"}, request=request)

    async def scenario():
        _install_mock_transport(monkeypatch, handler)
        from sharedlib.api.call_helper import call_service_or_raise

        manager = pooled.INTERNAL_CLIENT
        await manager.close()
        response = await call_service_or_raise(
            "https://service.test/v1/tasks?source=chat",
            method="POST",
            payload={"task": "unchanged"},
            headers={"X-User-Id": "u-7", "X-Tenant-Id": "tenant-7"},
            timeout=6.5,
        )
        assert response == {"accepted": True, "request_id": "r-17"}
        request = observed[0]
        assert request.method == "POST"
        assert str(request.url) == "https://service.test/v1/tasks?source=chat"
        assert json.loads(request.content) == {"task": "unchanged"}
        assert request.headers["x-user-id"] == "u-7"
        assert request.headers["x-tenant-id"] == "tenant-7"
        assert request.extensions["timeout"] == {
            "connect": 6.5, "read": 6.5, "write": 6.5, "pool": 6.5
        }
        await manager.close()

    asyncio.run(scenario())


def test_request_scope_reuses_clients_and_closes_them(monkeypatch):
    """Agent requests can reuse keep-alive connections without leaking loops."""
    created = []

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(
            lambda request: httpx.Response(200, json={"ok": True}, request=request)
        )
        client = _REAL_ASYNC_CLIENT(*args, **kwargs)
        created.append(client)
        return client

    monkeypatch.setattr(pooled.httpx, "AsyncClient", factory)

    async def scenario():
        async with pooled.request_scoped_http_clients():
            for _ in range(6):
                async with pooled.scoped_request_client(timeout=2.0) as client:
                    response = await client.get("https://unit.test/ping")
                    assert response.status_code == 200
            manager = pooled.HTTPClientManager(base_url="https://unit.test")
            for _ in range(2):
                async with pooled.pooled_request_client(manager, timeout=3.0) as client:
                    response = await client.get("/status")
                    assert response.status_code == 200
            assert len(created) == 2  # one generic client plus one manager client
            assert not any(client.is_closed for client in created)
        assert all(client.is_closed for client in created)

    asyncio.run(scenario())


def test_request_scopes_do_not_share_clients_across_requests(monkeypatch):
    created = []

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(
            lambda request: httpx.Response(200, json={"ok": True}, request=request)
        )
        client = _REAL_ASYNC_CLIENT(*args, **kwargs)
        created.append(client)
        return client

    monkeypatch.setattr(pooled.httpx, "AsyncClient", factory)

    async def scenario():
        for _ in range(2):
            async with pooled.request_scoped_http_clients():
                async with pooled.scoped_request_client(timeout=2.0) as client:
                    response = await client.get("https://unit.test/ping")
                    assert response.status_code == 200
        assert len(created) == 2
        assert all(client.is_closed for client in created)

    asyncio.run(scenario())
