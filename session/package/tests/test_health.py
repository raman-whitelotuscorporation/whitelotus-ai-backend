"""Smoke test the registered session-service message handlers."""
from sharedlib.base import BaseHandler
import package.app.handlers.session_handlers  # noqa: F401


def test_session_handler_registry_loads():
    BaseHandler.sub_classes.clear()
    BaseHandler.initialize()
    assert {"session_create", "session_get_single", "session_get_all", "session_delete"}.issubset(
        BaseHandler.sub_classes
    )
