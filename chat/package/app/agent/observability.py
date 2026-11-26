"""Low-overhead structured agent telemetry and budgets."""
from __future__ import annotations
import logging
import time
import uuid

logger = logging.getLogger("package.app.agent")


def new_trace_id() -> str:
    return uuid.uuid4().hex[:16]


def now() -> float:
    return time.monotonic()


def log_event(trace_id: str, event: str, **fields: object) -> None:
    safe = {k: v for k, v in fields.items() if k not in {"prompt", "content", "token", "access_token"}}
    logger.info("agent_event trace=%s event=%s %s", trace_id, event, safe)
