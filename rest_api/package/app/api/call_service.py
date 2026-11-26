"""
rest_api/call_service.py — Inter-service communication via RabbitMQ.
Mirrors mrkutil acall_service() / atrigger_service() signature exactly.

Usage (unchanged across all api/*.py files):
    data = await acall_service(
        request_data={"method": "login", "request": {...}},
        destination=settings.EXCHANGE_USER,
        source=settings.EXCHANGE_REST_API,
    )
    # Returns: {"code": int, "response": dict}

    await atrigger_service(
        request_data={"method": "email", "request": {...}},
        destination=settings.EXCHANGE_NOTIFY,
        source=settings.EXCHANGE_REST_API,
    )
    # Fire-and-forget — no return value
"""
from sharedlib.communication import acall_service, atrigger_service

__all__ = ["acall_service", "atrigger_service"]
