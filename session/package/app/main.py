import asyncio
import logging
import logging.config

from package.app.settings import settings
from package.app.db import get_sync_session
from sharedlib.communication import listen
from sharedlib.logging_config import get_logging_config

import package.app.handlers.session_handlers  # noqa: F401

logging.config.dictConfig(
    get_logging_config(settings.LOG_LEVEL, settings.JSON_FORMAT, api=False)
)
logger = logging.getLogger("main")


def _log_alembic_version() -> None:
    try:
        with get_sync_session() as db:
            row = db.execute(
                __import__("sqlalchemy").text("SELECT version_num FROM alembic_version LIMIT 1")
            ).fetchone()
            version = row[0] if row else "<no row>"
    except Exception as exc:
        version = f"<error: {type(exc).__name__}>"
    logger.info("alembic_version=%s", version)


async def main():
    _log_alembic_version()
    logger.info(
        "Session service starting — exchange=%s queue=%s",
        settings.EXCHANGE_SESSION, settings.QUEUE_SESSION,
    )
    await listen(
        exchange=settings.EXCHANGE_SESSION,
        exchange_type=settings.EXCHANGE_TYPE_SESSION,
        queue=settings.QUEUE_SESSION,
    )


def dev():
    asyncio.run(main())


def prod():
    asyncio.run(main())


if __name__ == "__main__":
    asyncio.run(main())
