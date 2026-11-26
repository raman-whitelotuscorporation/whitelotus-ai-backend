"""Health/registration sanity checks for the user-service handler registry."""

def test_user_handlers_are_registered_without_assuming_a_fastapi_app():
    from sharedlib.base import BaseHandler
    import package.app.handlers.user_handlers  # noqa: F401
    BaseHandler.initialize()

    assert {"get_all", "user_delete", "update_role", "user_create", "login"}.issubset(
        BaseHandler.sub_classes
    )
