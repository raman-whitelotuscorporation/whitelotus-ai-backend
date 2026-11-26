import os
"""
user/main.py — RabbitMQ subscriber entrypoint.
Mirrors Devops_testing pattern: listen() blocks forever, dispatching to BaseHandler subclasses.
"""
import asyncio
import logging
import logging.config

from package.app.settings import settings
from package.app.crypto import assert_encryption_key
from sharedlib.communication import listen
from sharedlib.logging_config import get_logging_config

# Import all handlers so BaseHandler.sub_classes registry is populated
import package.app.handlers.user_handlers  # noqa: F401

logging.config.dictConfig(
    get_logging_config(settings.LOG_LEVEL, settings.JSON_FORMAT, api=False)
)
logger = logging.getLogger("main")


async def main():
    from sharedlib.security import assert_production_secrets
    assert_production_secrets({
        "INTERNAL_SECRET": settings.INTERNAL_SECRET,
        "JWT_SECRET_KEY": os.getenv("JWT_SECRET_KEY"),
        "TOKEN_ENCRYPTION_KEY": settings.TOKEN_ENCRYPTION_KEY,
    })
    assert_encryption_key()
    logger.info(
        "User service starting — exchange=%s queue=%s",
        settings.EXCHANGE_USER, settings.QUEUE_USER,
    )
    await listen(
        exchange=settings.EXCHANGE_USER,
        exchange_type=settings.EXCHANGE_TYPE_USER,
        queue=settings.QUEUE_USER,
    )


def dev():
    asyncio.run(main())


def prod():
    asyncio.run(main())


if __name__ == "__main__":
    asyncio.run(main())
