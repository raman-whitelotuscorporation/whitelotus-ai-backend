"""Bounded provider retries with jitter and a per-provider circuit breaker."""
from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable


class CircuitOpenError(RuntimeError):
    """Raised when a provider circuit is open and a call is rejected early."""


@dataclass(slots=True)
class CircuitSnapshot:
    state: str
    failures: int
    opened_until: float


class CircuitBreaker:
    def __init__(self, *, failure_threshold: int = 4, reset_seconds: float = 30.0, clock: Callable[[], float] = time.monotonic):
        self.failure_threshold = max(1, int(failure_threshold))
        self.reset_seconds = max(0.01, float(reset_seconds))
        self._clock = clock
        self._failures = 0
        self._opened_until = 0.0
        self._half_open_probe = False
        self._lock = asyncio.Lock()

    async def before_call(self) -> str:
        async with self._lock:
            now = self._clock()
            if self._opened_until > 0:
                if now < self._opened_until:
                    raise CircuitOpenError("provider circuit is open")
                if self._half_open_probe:
                    raise CircuitOpenError("provider circuit is waiting for its half-open probe")
                self._half_open_probe = True
                return "half_open"
            return "closed"

    async def record_success(self) -> None:
        async with self._lock:
            self._failures = 0
            self._opened_until = 0.0
            self._half_open_probe = False

    async def record_failure(self) -> None:
        async with self._lock:
            self._failures += 1
            self._half_open_probe = False
            if self._opened_until > 0 or self._failures >= self.failure_threshold:
                self._opened_until = self._clock() + self.reset_seconds

    async def record_neutral(self) -> None:
        async with self._lock:
            self._half_open_probe = False

    async def snapshot(self) -> CircuitSnapshot:
        async with self._lock:
            if self._opened_until <= 0:
                state = "closed"
            elif self._clock() < self._opened_until:
                state = "open"
            else:
                state = "half_open"
            return CircuitSnapshot(state, self._failures, self._opened_until)


_BREAKERS: dict[str, CircuitBreaker] = {}


def get_circuit_breaker(provider: str, *, failure_threshold: int = 4, reset_seconds: float = 30.0) -> CircuitBreaker:
    key = str(provider or "unknown").casefold()
    breaker = _BREAKERS.get(key)
    if breaker is None:
        breaker = CircuitBreaker(failure_threshold=failure_threshold, reset_seconds=reset_seconds)
        _BREAKERS[key] = breaker
    else:
        breaker.failure_threshold = max(1, int(failure_threshold))
        breaker.reset_seconds = max(0.01, float(reset_seconds))
    return breaker


def is_retryable_provider_error(exc: BaseException) -> bool:
    # _EmptyLLMResponse is retryable: the provider responded but with no visible
    # content (e.g. reasoning tokens consumed the budget). Retry with adjustments.
    if type(exc).__name__ == "_EmptyLLMResponse":
        return True
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError, ConnectionError)):
        return True
    try:
        import httpx
        if isinstance(exc, (httpx.TimeoutException, httpx.TransportError)):
            return True
        if isinstance(exc, httpx.HTTPStatusError):
            return int(exc.response.status_code) >= 500 or int(exc.response.status_code) == 429
    except Exception:
        pass
    status = getattr(exc, "status_code", None)
    # 429 (rate limit) is transient: back off and retry instead of failing the batch/step.
    # NOTE: a *daily* quota 429 (e.g. OpenRouter ":free" models) will keep failing after
    # the retries; that needs a paid model/credits, not code.
    return isinstance(status, int) and (status >= 500 or status == 429)


def is_provider_failure(exc: BaseException) -> bool:
    # Authentication, validation and authorization errors do not trip a provider circuit.
    if isinstance(exc, (PermissionError, ValueError, TypeError, CircuitOpenError)):
        return False
    return is_retryable_provider_error(exc) or isinstance(exc, OSError)


async def call_with_resilience(
    provider: str,
    operation: str,
    call: Callable[[], Awaitable[Any]],
    *,
    timeout_seconds: float,
    max_retries: int = 2,
    retryable: bool = True,
    retry_base_seconds: float = 0.25,
    retry_max_seconds: float = 2.0,
    jitter: Callable[[float, float], float] = random.uniform,
    sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    breaker: CircuitBreaker | None = None,
) -> Any:
    """Run one provider operation, retry only safe failures and only when enabled.

    A protected write should pass ``retryable=False``: timeouts can occur after the
    provider has performed a side effect, so an automatic retry could duplicate it.
    """
    circuit = breaker or get_circuit_breaker(provider)
    await circuit.before_call()
    attempts = max(1, int(max_retries) + 1) if retryable else 1
    try:
        for attempt in range(attempts):
            try:
                result = await asyncio.wait_for(call(), timeout=max(0.01, float(timeout_seconds)))
                result_status = str(getattr(result, "status", "ok") or "ok")
                if result_status not in {"ok", "success", "partial"}:
                    status_code = getattr(result, "http_status", None)
                    is_transient = (
                        result_status in {"timeout", "rate_limited"}
                        or (
                            isinstance(status_code, int)
                            and (status_code == 429 or status_code >= 500)
                        )
                    )
                    if retryable and is_transient and attempt + 1 < attempts:
                        delay_ceiling = min(
                            max(0.0, float(retry_max_seconds)),
                            max(0.0, float(retry_base_seconds)) * (2 ** attempt),
                        )
                        await circuit.record_neutral()
                        await sleep(max(0.0, float(jitter(0.0, delay_ceiling))))
                        continue
                    if is_transient:
                        await circuit.record_failure()
                    else:
                        await circuit.record_neutral()
                    return result
                await circuit.record_success()
                return result
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                retry_this = retryable and is_retryable_provider_error(exc) and attempt + 1 < attempts
                if not retry_this:
                    if is_provider_failure(exc):
                        await circuit.record_failure()
                    else:
                        await circuit.record_neutral()
                    raise
                delay_ceiling = min(max(0.0, float(retry_max_seconds)), max(0.0, float(retry_base_seconds)) * (2 ** attempt))
                await sleep(max(0.0, float(jitter(0.0, delay_ceiling))))
    except CircuitOpenError:
        raise
    except asyncio.CancelledError:
        await circuit.record_neutral()
        raise
    except BaseException:
        raise
    await circuit.record_success()
    raise RuntimeError(f"Provider operation {operation} exhausted without a result")
