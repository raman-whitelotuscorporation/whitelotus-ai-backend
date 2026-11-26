"""
test_health.py — basic health check for integrations service.
"""
import pytest


@pytest.mark.asyncio
async def test_ping(client):
    resp = await client.get("/api/integrations-svc/ping")
    assert resp.status_code == 200
    assert resp.json() == {"pong": True}
