"""Shared security helpers for internal service boundaries and startup checks."""
from __future__ import annotations

import hashlib
import hmac
import os
from collections.abc import Mapping

_PLACEHOLDER_FRAGMENTS = ("change", "secret", "example", "test", "password")
_REQUIRED_SECRET_NAMES = ("INTERNAL_SECRET", "JWT_SECRET_KEY", "TOKEN_ENCRYPTION_KEY")


def constant_time_secret_match(supplied: str | None, expected: str | None) -> bool:
    """Compare internal secrets in constant time, rejecting missing values."""
    if not supplied or not expected:
        return False
    return hmac.compare_digest(str(supplied).encode("utf-8"), str(expected).encode("utf-8"))


def _is_production_environment(app_env: str | None = None) -> bool:
    """Return True when running in a production environment.

    Production is detected by either:
    - APP_ENV set to 'prod' or 'production', OR
    - APP_ENV absent/empty AND DEVELOP != 'true'

    This ensures deployments that use DEVELOP=false (without setting APP_ENV)
    are correctly treated as production.
    """
    _app_env = (app_env if app_env is not None else os.getenv("APP_ENV", "")).strip().casefold()
    if _app_env in {"prod", "production"}:
        return True
    if _app_env == "":
        # No APP_ENV set — fall back to DEVELOP flag.
        # DEVELOP=true means local development; anything else (false, absent) is production.
        return os.getenv("DEVELOP", "true").strip().lower() != "true"
    # APP_ENV is set to a non-production value (e.g. 'development', 'staging').
    return False


def assert_production_secrets(
    secrets: Mapping[str, str | None],
    *,
    app_env: str | None = None,
) -> None:
    """Fail closed when a production process is configured with known defaults.

    Secret values and names are never included in the exception message.
    """
    if not _is_production_environment(app_env):
        return
    unsafe = []
    required = set(_REQUIRED_SECRET_NAMES)
    required.update(secrets.keys())
    for name in sorted(required):
        value = secrets.get(name)
        normalized = str(value or "").strip().casefold()
        if (
            not normalized
            or len(normalized) < 32
            or any(fragment in normalized for fragment in _PLACEHOLDER_FRAGMENTS)
        ):
            unsafe.append(name)
    if unsafe:
        raise RuntimeError(
            "Unsafe production secret configuration for: " + ", ".join(sorted(unsafe))
            + ". Set unique, high-entropy secret values before startup."
        )


def compute_message_sig(secret: str, method: str, user_id: str, tenant_id: str, corr_id: str) -> str:
    """Compute an HMAC-SHA256 signature over RAG message identity fields.

    The signature covers the fields that establish who is making the request
    and which tenant's data is being accessed. corr_id prevents replay.
    """
    msg = f"{method}:{user_id}:{tenant_id}:{corr_id}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def verify_message_sig(
    secret: str,
    supplied_sig: str | None,
    method: str,
    user_id: str,
    tenant_id: str,
    corr_id: str,
) -> bool:
    """Verify an HMAC-SHA256 message signature in constant time.

    Returns False (not raises) so callers can decide the rejection policy.
    """
    if not supplied_sig or not secret:
        return False
    expected = compute_message_sig(secret, method, user_id, tenant_id, corr_id)
    return hmac.compare_digest(
        supplied_sig.encode("utf-8"),
        expected.encode("utf-8"),
    )
