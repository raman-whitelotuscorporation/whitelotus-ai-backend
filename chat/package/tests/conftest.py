"""Shared pytest fixtures for the RabbitMQ-backed chat service."""
import pytest


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"
