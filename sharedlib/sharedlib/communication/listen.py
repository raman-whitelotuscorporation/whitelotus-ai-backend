"""Async RabbitMQ listener with isolated worker pools for sync handlers."""
from __future__ import annotations
import asyncio
import concurrent.futures
import json
import logging
import os

import aio_pika

from sharedlib.base import BaseHandler
from sharedlib.responses import ServiceResponse

logger = logging.getLogger(__name__)
_RABBIT_URL = lambda: os.getenv("RABBIT_URL", "amqp://guest:guest@rabbitmq:5672/")
_HANDLER_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=max(2, int(os.getenv("HANDLER_MAX_WORKERS", "4"))),
    thread_name_prefix="wl-handler",
)
_INGEST_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=max(1, int(os.getenv("INGEST_MAX_WORKERS", "1"))),
    thread_name_prefix="wl-ingest",
)
_INGEST_METHODS = frozenset({"ingest_text", "ingest_file", "document_update_text"})


async def _handle_message(
    message: aio_pika.IncomingMessage,
    exchange_name: str,
    queue_name: str,
    channel: aio_pika.abc.AbstractChannel,
    pre_message_hook=None,
) -> None:
    async with message.process():
        try:
            body = json.loads(message.body)
        except Exception as exc:
            logger.error("listen: failed to parse message body: %s", exc)
            return

        # Never process a response as a new request. This is the hard stop that
        # prevents a bad reply_to configuration from feeding responses back into
        # a service queue.
        headers = message.headers or {}
        if headers.get("x-wl-message-type") == "response":
            logger.warning(
                "listen: ignoring response message on request queue=%s corr_id=%s",
                queue_name, message.correlation_id or "",
            )
            return

        data = body.get("data", {})
        meta = body.get("meta", {})
        corr_id = meta.get("correlationId", "")
        source = meta.get("source", "")
        method = data.get("method") if isinstance(data, dict) else None

        # Run the pre-message hook (e.g. signature verification) before dispatch.
        # A hook returning False causes the message to be silently dropped.
        if pre_message_hook is not None:
            try:
                allowed = pre_message_hook(data if isinstance(data, dict) else {}, meta, corr_id)
            except Exception as hook_exc:
                logger.error("listen: pre_message_hook raised method=%s corr_id=%s: %s", method, corr_id, hook_exc)
                allowed = False
            if not allowed:
                return

        try:
            if method:
                loop = asyncio.get_running_loop()
                executor = _INGEST_EXECUTOR if method in _INGEST_METHODS else _HANDLER_EXECUTOR
                response = await loop.run_in_executor(executor, BaseHandler.process_data, data, corr_id)
            else:
                response = ServiceResponse(400, "Missing method in request")
        except Exception as exc:
            logger.exception("listen: handler error method=%s: %s", method, exc)
            response = ServiceResponse(500, f"Service error: method={method} corr_id={corr_id}")

        if message.reply_to and source:
            # A service must never publish an RPC response back to its own request
            # queue. Old/stale producers can contain a bad reply_to value; acking
            # such a message instead of replying breaks the potential feedback loop.
            if message.reply_to == queue_name:
                logger.error(
                    "listen: refusing self-reply method=%s corr_id=%s reply_to=%s",
                    method, corr_id, message.reply_to,
                )
                return
            try:
                await channel.default_exchange.publish(
                    aio_pika.Message(
                        body=json.dumps({"data": response}).encode(),
                        correlation_id=corr_id,
                        content_type="application/json",
                        headers={"x-wl-message-type": "response"},
                    ),
                    routing_key=message.reply_to,
                )
                logger.info("listen: replied method=%s → %s code=%s", method, source, response.get("code"))
            except Exception as exc:
                # The request is still acknowledged by message.process(); a failed
                # reply must not be requeued and processed repeatedly.
                logger.error("listen: reply failed corr_id=%s: %s", corr_id, exc)


async def listen(
    exchange: str,
    exchange_type: str = "direct",
    queue: str = "",
    base_handler: type = None,
    max_retries: int = 10,
    retry_delay: float = 3.0,
    pre_message_hook=None,
) -> None:
    for attempt in range(1, max_retries + 1):
        try:
            connection = await aio_pika.connect_robust(_RABBIT_URL())
            break
        except Exception as exc:
            if attempt == max_retries:
                logger.error("listen: could not connect to RabbitMQ after %d attempts: %s", max_retries, exc)
                raise
            logger.warning("listen: RabbitMQ not ready (attempt %d/%d), retrying in %.0fs...", attempt, max_retries, retry_delay)
            await asyncio.sleep(retry_delay)

    channel = await connection.channel()
    await channel.set_qos(prefetch_count=10)
    mq_exchange = await channel.declare_exchange(
        exchange,
        aio_pika.ExchangeType.FANOUT if exchange_type == "fanout" else aio_pika.ExchangeType.DIRECT,
        durable=True,
    )
    mq_queue = await channel.declare_queue(queue or f"{exchange}_queue", durable=True)
    await mq_queue.bind(mq_exchange)
    logger.info("listen: bound to exchange=%s queue=%s", exchange, mq_queue.name)

    async with mq_queue.iterator() as queue_iter:
        async for message in queue_iter:
            asyncio.create_task(_handle_message(message, exchange, mq_queue.name, channel, pre_message_hook))
