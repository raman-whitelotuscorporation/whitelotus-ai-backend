"""
Inbound webhook handlers — Jira, Slack, Microsoft Teams.

Each provider uses a different signature scheme. All of them FAIL CLOSED: when the
shared secret is not configured the endpoint rejects every request, because an
unauthenticated public webhook would let anyone inject events.
  Jira    — HMAC-SHA256 ``X-Hub-Signature: sha256=<hex>`` (webhook secret) or, for
            admin webhooks that cannot sign, a constant-time ``X-Webhook-Secret``
            header / ``?secret=`` query value equal to JIRA_WEBHOOK_SECRET
  Slack   — HMAC-SHA256 of versioned payload, header: X-Slack-Signature
  Teams   — HMAC-SHA256 of raw body with client secret, header: X-Teams-Signature

Verified events are:
  1. Persisted to webhook_events table (fire-and-forget)
  2. Published to Redis channel "webhook:{provider}" for real-time consumers
"""
from __future__ import annotations
import hashlib
import hmac
import json
import asyncio
import logging
import time

import httpx
from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from package.app.settings import settings

router = APIRouter()
logger = logging.getLogger(__name__)

_REDIS_CHANNEL_PREFIX = "webhook:"
# Strong references: the event loop only keeps weak references to tasks, so an
# un-referenced fire-and-forget task can be garbage collected before it finishes.
_BACKGROUND_TASKS: set[asyncio.Task] = set()


def _spawn(coro) -> None:
    task = asyncio.ensure_future(coro)
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)


# ── Signature helpers ─────────────────────────────────────────────────────────

def _verify_slack(body: bytes, sig_header: str, ts_header: str) -> bool:
    """Verify X-Slack-Signature using v0 HMAC-SHA256."""
    if not settings.SLACK_SIGNING_SECRET:
        logger.warning("slack webhook rejected: SLACK_SIGNING_SECRET is not configured")
        return False
    try:
        ts = int(ts_header)
        if abs(time.time() - ts) > 300:  # replay protection: 5-minute window
            return False
        base = f"v0:{ts}:{body.decode('utf-8', errors='replace')}"
        expected = "v0=" + hmac.new(
            settings.SLACK_SIGNING_SECRET.encode(),
            base.encode(),
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, sig_header)
    except Exception:
        return False


def _verify_teams(body: bytes, sig_header: str) -> bool:
    """Verify X-Teams-Signature using HMAC-SHA256 with client secret."""
    if not settings.TEAMS_WEBHOOK_SECRET:
        logger.warning("teams webhook rejected: TEAMS_WEBHOOK_SECRET is not configured")
        return False
    try:
        expected = hmac.new(
            settings.TEAMS_WEBHOOK_SECRET.encode(),
            body,
            hashlib.sha256,
        ).hexdigest()
        return hmac.compare_digest(expected, sig_header)
    except Exception:
        return False


def _verify_jira(body: bytes, hub_signature: str, shared_secret: str) -> bool:
    """Verify a Jira webhook with its secret. Fails closed when no secret is set."""
    secret = settings.JIRA_WEBHOOK_SECRET
    if not secret:
        logger.warning("jira webhook rejected: JIRA_WEBHOOK_SECRET is not configured")
        return False
    try:
        if hub_signature:
            expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
            return hmac.compare_digest(expected, hub_signature.strip())
        if shared_secret:
            return hmac.compare_digest(secret.encode(), shared_secret.encode())
    except Exception:
        return False
    return False


# ── Persistence + pub/sub ─────────────────────────────────────────────────────

async def _store_and_publish(provider: str, event_type: str, payload: dict) -> None:
    """Persist event to DB and publish to Redis. Fire-and-forget — never raises."""
    payload_json = json.dumps(payload, default=str)[:65535]
    try:
        from sharedlib.db.database import AsyncSessionLocal
        from sharedlib.db.models import WebhookEvent
        async with AsyncSessionLocal() as session:
            session.add(WebhookEvent(
                provider=provider,
                event_type=event_type,
                payload_json=payload_json,
            ))
            await session.commit()
    except Exception as e:
        logger.warning("webhook db write failed provider=%s err=%s", provider, e)

    try:
        from package.app.managers.cache import get_redis
        await get_redis().publish(
            f"{_REDIS_CHANNEL_PREFIX}{provider}",
            json.dumps({"event_type": event_type, "payload": payload}, default=str),
        )
    except Exception as e:
        logger.warning("webhook redis publish failed provider=%s err=%s", provider, e)


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.post("/webhooks/jira")
async def jira_webhook(
    request: Request,
    x_atlassian_token: str = Header(default="", alias="X-Atlassian-Token"),  # kept: frozen API contract
    x_hub_signature: str = Header(default="", alias="X-Hub-Signature"),
    x_webhook_secret: str = Header(default="", alias="X-Webhook-Secret"),
):
    """Jira webhook; authenticated with JIRA_WEBHOOK_SECRET (HMAC or shared secret)."""
    body = await request.body()
    if not _verify_jira(body, x_hub_signature, x_webhook_secret or request.query_params.get("secret", "")):
        logger.warning("jira webhook authentication failed")
        raise HTTPException(401, "Invalid signature")
    try:
        payload = json.loads(body)
    except Exception:
        raise HTTPException(400, "Invalid JSON")

    event_type = payload.get("webhookEvent", "unknown")
    logger.info("jira webhook event=%s", event_type)
    _spawn(_store_and_publish("jira", event_type, payload))
    return JSONResponse({"ok": True, "event": event_type})


@router.post("/webhooks/slack")
async def slack_webhook(
    request: Request,
    x_slack_signature: str = Header(default="", alias="X-Slack-Signature"),
    x_slack_request_timestamp: str = Header(default="0", alias="X-Slack-Request-Timestamp"),
):
    body = await request.body()
    if not _verify_slack(body, x_slack_signature, x_slack_request_timestamp):
        logger.warning("slack webhook signature mismatch")
        raise HTTPException(401, "Invalid signature")

    try:
        payload = json.loads(body)
    except Exception:
        raise HTTPException(400, "Invalid JSON")

    # Slack URL verification challenge (required when first registering the endpoint)
    if payload.get("type") == "url_verification":
        return JSONResponse({"challenge": payload.get("challenge", "")})

    event_type = (payload.get("event") or {}).get("type", payload.get("type", "unknown"))
    logger.info("slack webhook event=%s", event_type)
    _spawn(_store_and_publish("slack", event_type, payload))
    return JSONResponse({"ok": True, "event": event_type})


@router.post("/webhooks/teams")
async def teams_webhook(
    request: Request,
    x_teams_signature: str = Header(default="", alias="X-Teams-Signature"),
):
    """
    Microsoft Teams webhook endpoint.
    
    Teams sends events with HMAC-SHA256 signature in X-Teams-Signature header
    using the client secret as the key. Events include message, channel, and
    meeting activities.
    """
    body = await request.body()
    if not _verify_teams(body, x_teams_signature):
        logger.warning("teams webhook signature mismatch")
        raise HTTPException(401, "Invalid signature")

    try:
        payload = json.loads(body)
    except Exception:
        raise HTTPException(400, "Invalid JSON")

    # Teams sends event type in 'type' field or nested in 'event.type'
    event_type = payload.get("type", "unknown")
    logger.info("teams webhook event=%s", event_type)
    _spawn(_store_and_publish("teams", event_type, payload))
    return JSONResponse({"ok": True, "event": event_type})
