from __future__ import annotations

import asyncio

import pytest

from package.app.agent.resilience import (
    CircuitBreaker,
    CircuitOpenError,
    call_with_resilience,
    is_retryable_provider_error,
)


class ProviderError(RuntimeError):
    def __init__(self, status_code):
        self.status_code = status_code
        super().__init__(f"provider status {status_code}")


@pytest.mark.asyncio
async def test_retry_5xx_with_bounded_jitter_then_succeed():
    attempts = 0
    sleeps = []
    async def call():
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise ProviderError(503)
        return "ok"
    async def sleep(value):
        sleeps.append(value)
    result = await call_with_resilience(
        "provider-retry-test", "read", call, timeout_seconds=1, max_retries=2,
        retry_base_seconds=0.2, retry_max_seconds=0.3, jitter=lambda lo, hi: hi, sleep=sleep,
        breaker=CircuitBreaker(failure_threshold=4, reset_seconds=10),
    )
    assert result == "ok"
    assert attempts == 3
    assert sleeps == [0.2, 0.3]


@pytest.mark.asyncio
async def test_write_timeout_is_never_retried():
    attempts = 0
    async def call():
        nonlocal attempts
        attempts += 1
        raise TimeoutError("provider timeout")
    with pytest.raises(TimeoutError):
        await call_with_resilience("provider-write-test", "write", call, timeout_seconds=1, max_retries=5, retryable=False, breaker=CircuitBreaker())
    assert attempts == 1


@pytest.mark.asyncio
async def test_breaker_closed_open_and_half_open_transitions():
    current = [0.0]
    breaker = CircuitBreaker(failure_threshold=2, reset_seconds=5, clock=lambda: current[0])
    await breaker.before_call()
    await breaker.record_failure()
    assert (await breaker.snapshot()).state == "closed"
    await breaker.before_call()
    await breaker.record_failure()
    assert (await breaker.snapshot()).state == "open"
    with pytest.raises(CircuitOpenError):
        await breaker.before_call()
    current[0] = 6.0
    assert await breaker.before_call() == "half_open"
    with pytest.raises(CircuitOpenError):
        await breaker.before_call()
    await breaker.record_success()
    assert (await breaker.snapshot()).state == "closed"


@pytest.mark.asyncio
async def test_timeout_is_retryable_and_terminal_failure_opens_breaker():
    breaker = CircuitBreaker(failure_threshold=1, reset_seconds=10)
    async def fail():
        raise TimeoutError("unavailable")
    with pytest.raises(TimeoutError):
        await call_with_resilience("test-timeout", "read", fail, timeout_seconds=1, max_retries=0, breaker=breaker)
    assert (await breaker.snapshot()).state == "open"
    assert is_retryable_provider_error(ProviderError(503))
    assert not is_retryable_provider_error(ProviderError(400))
