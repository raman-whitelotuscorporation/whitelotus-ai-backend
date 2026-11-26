"""Fixtures for the RabbitMQ-backed service handler tests.

These services do not expose a FastAPI ASGI ``app``; the REST API is served by
rest_api. Tests import handler registries in the service's isolated environment.
"""
from __future__ import annotations

import pytest


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"
