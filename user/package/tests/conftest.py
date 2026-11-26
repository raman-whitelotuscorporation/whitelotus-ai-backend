"""Shared pytest setup for the RabbitMQ-backed user service."""
import pytest


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"
