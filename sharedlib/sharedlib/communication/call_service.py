"""
sharedlib/communication/call_service.py
Mirrors mrkutil acall_service() / call_service() exactly.

RPC pattern:
  - Publisher sends {data: request_data, meta: {source, correlationId}} to destination exchange
  - Waits on a temp reply queue for the response
  - Returns response["data"] → {"code": int, "response": dict}

RABBIT_URL env var: amqp://user:pass@rabbitmq:5672/
"""
from __future__ import annotations
import asyncio
import json
import logging
import os
import uuid

import aio_pika

logger = logging.getLogger(__name__)

_RABBIT_URL = lambda: os.getenv("RABBIT_URL", "amqp://guest:guest@rabbitmq:5672/")


async def acall_service(
    request_data: dict,
    destination: str,
    source: str,
    corr_id: str | None = None,
    timeout: float = 120.0,
    meta_extra: dict | None = None,
) -> dict:
    """
    Async RPC call — mirrors mrkutil acall_service() exactly.
    Publishes to destination exchange, waits for reply on temp queue.
    Returns: {"code": int, "response": dict}

    meta_extra: optional dict merged into the message meta field, used to
    carry authentication fields such as HMAC signatures without modifying
    the request_data payload.
    """
    if not corr_id:
        corr_id = str(uuid.uuid4())

    try:
        connection = await aio_pika.connect_robust(_RABBIT_URL())
        async with connection:
            channel = await connection.channel()

            # Non-exclusive auto-delete queue — exclusive queues are only
            # accessible from the connection that created them, which breaks
            # when the reply comes back on a different connection.
            reply_queue = await channel.declare_queue(
                f"temp_{corr_id.replace("-", "")}", exclusive=False, auto_delete=True, durable=False
            )

            dest_exchange = await channel.declare_exchange(
                destination, aio_pika.ExchangeType.DIRECT, durable=True
            )

            payload = {
                "data": request_data,
                "meta": {"source": source, "correlationId": corr_id, **(meta_extra or {})},
            }

            future: asyncio.Future = asyncio.get_event_loop().create_future()

            async def on_response(message: aio_pika.IncomingMessage):
                async with message.process():
                    if message.correlation_id == corr_id and not future.done():
                        future.set_result(json.loads(message.body))

            await reply_queue.consume(on_response)

            # For direct exchange the routing key must match the queue binding key
            # Convention: wl_user_exchange → wl_user_queue
            dest_routing_key = destination.replace("_exchange", "_queue")

            await dest_exchange.publish(
                aio_pika.Message(
                    body=json.dumps(payload).encode(),
                    correlation_id=corr_id,
                    reply_to=reply_queue.name,
                    content_type="application/json",
                    headers={"x-wl-message-type": "request"},
                ),
                routing_key=dest_routing_key,
            )

            response = await asyncio.wait_for(future, timeout=timeout)
            logger.info(
                "acall_service %s → %s response code=%s",
                request_data.get("method"), destination,
                response.get("data", {}).get("code"),
            )
            return response["data"]

    except asyncio.TimeoutError:
        logger.error("acall_service timeout method=%s dest=%s", request_data.get("method"), destination)
        return {"code": 504, "response": {"message": "Service timeout"}}
    except Exception as e:
        logger.exception("acall_service error method=%s dest=%s: %s", request_data.get("method"), destination, e)
        return {"code": 502, "response": {"message": "Bad gateway"}}


def call_service(
    request_data: dict,
    destination: str,
    source: str,
    corr_id: str | None = None,
    timeout: float = 30.0,
) -> dict:
    """
    Sync RPC call — mirrors mrkutil call_service() for use inside sync handlers.
    Runs acall_service in a new event loop.
    """
    return asyncio.run(
        acall_service(request_data, destination, source, corr_id, timeout)
    )
