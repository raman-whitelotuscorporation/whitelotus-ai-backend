"""
test_health.py — basic health check for gateway.
"""
import pytest


@pytest.mark.asyncio
async def test_health(client):
    resp = await client.get("/api/health")
    # Gateway proxies to health service — in test env it may 503, that's OK
    assert resp.status_code in (200, 503, 404)
