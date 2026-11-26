"""Tenant-scoped provider connection state."""
from __future__ import annotations
import logging
from datetime import datetime, timedelta, timezone
from typing import Literal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from sharedlib.db.database import AsyncSessionLocal
from sharedlib.db.models import PluginConnection, User
from sharedlib.tenant_scope import normalize_tenant_id, tenant_matches

logger = logging.getLogger(__name__)

_KNOWN_PLUGINS = {"email", "jira", "slack", "teams", "google_cal", "google_drive"}

ConnectionStatus = Literal[
    "connected",
    "not_connected",
    "disconnected",
    "reauthorization_required",
    "configuration_error",
    "temporarily_unavailable",
    "unknown",
]

_TRANSIENT_REASONS = {"provider_5xx", "network_error"}
_REAUTH_REASONS = {"grant_revoked", "no_refresh_token"}
_TEMP_UNAVAIL_TTL = timedelta(minutes=5)

# Write modes used by set_user_connection
_MODE_RECONNECT = "reconnect"   # OAuth callback success / explicit reconnect
_MODE_DISCONNECT = "disconnect" # Explicit user disconnect
_MODE_FAILURE = "failure"       # Refresh or auth failure (conditional write)


def derive_status(row: PluginConnection | None, now: datetime | None = None) -> ConnectionStatus:
    """Derive the connection status from a PluginConnection row at read time."""
    if row is None:
        return "not_connected"
    if not row.is_active:
        reason = row.auth_failure_reason
        if reason is None:
            return "disconnected"
        if reason == "configuration_error":
            return "configuration_error"
        if reason in _REAUTH_REASONS:
            return "reauthorization_required"
        return "unknown"
    # is_active is True
    reason = row.auth_failure_reason
    ts = row.last_auth_failure_at
    if reason in _TRANSIENT_REASONS and ts is not None:
        _now = now or datetime.now(timezone.utc)
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        if (_now - ts) <= _TEMP_UNAVAIL_TTL:
            return "temporarily_unavailable"
    return "connected"


async def _resolve_tenant(session, user_id: str, tenant_id: str | None) -> str | None:
    row = await session.execute(select(User.tenant_id).where(User.user_id == user_id))
    actual = row.scalar_one_or_none()
    if not actual:
        return None
    actual = normalize_tenant_id(actual)
    if not tenant_matches(tenant_id, actual):
        return None
    return actual


async def get_user_connections(user_id: str, tenant_id: str | None = None) -> dict[str, bool]:
    """Return only connection rows in the owning tenant; DB/identity errors fail closed."""
    result: dict[str, bool] = {}
    try:
        async with AsyncSessionLocal() as session:
            effective_tenant = await _resolve_tenant(session, user_id, tenant_id)
            if not effective_tenant:
                return result
            rows = await session.execute(
                select(PluginConnection.plugin_name, PluginConnection.is_active)
                .where(
                    PluginConnection.tenant_id == effective_tenant,
                    PluginConnection.user_id == user_id,
                )
            )
            for plugin_name, is_active in rows:
                result[plugin_name] = bool(is_active)
    except Exception as e:
        logger.warning("get_user_connections failed user=%s error_type=%s", user_id, type(e).__name__)
    return result


async def get_user_connection_statuses(
    user_id: str, tenant_id: str | None = None
) -> dict[str, ConnectionStatus]:
    """Return derived ConnectionStatus for every known plugin for this user."""
    now = datetime.now(timezone.utc)
    statuses: dict[str, ConnectionStatus] = {p: "not_connected" for p in _KNOWN_PLUGINS}
    try:
        async with AsyncSessionLocal() as session:
            effective_tenant = await _resolve_tenant(session, user_id, tenant_id)
            if not effective_tenant:
                return statuses
            rows = await session.execute(
                select(PluginConnection)
                .where(
                    PluginConnection.tenant_id == effective_tenant,
                    PluginConnection.user_id == user_id,
                )
            )
            for (row,) in rows:
                statuses[row.plugin_name] = derive_status(row, now)
    except Exception as e:
        logger.warning("get_user_connection_statuses failed user=%s error_type=%s", user_id, type(e).__name__)
    return statuses


async def set_user_connection(
    user_id: str,
    plugin_name: str,
    is_active: bool,
    tenant_id: str | None = None,
    auth_failure_reason: str | None = None,
    observed_generation: int | None = None,
) -> None:
    """Upsert connection state with a tenant-bound conflict target.

    Write modes:
    - Reconnect (is_active=True, auth_failure_reason=None): increments
      connection_generation, clears all failure fields. Always wins.
    - Disconnect (is_active=False, auth_failure_reason=None): increments
      connection_generation, clears failure fields. Always wins.
    - Failure (auth_failure_reason is not None): does NOT increment generation.
      When observed_generation is supplied, the update is conditional on
      connection_generation matching that value — stale failure writes from
      old refresh attempts are silently discarded.
    """
    if plugin_name not in _KNOWN_PLUGINS:
        raise ValueError(f"Unknown plugin: {plugin_name}")

    is_failure_write = auth_failure_reason is not None
    now = datetime.now(timezone.utc)

    try:
        async with AsyncSessionLocal() as session:
            effective_tenant = await _resolve_tenant(session, user_id, tenant_id)
            if not effective_tenant:
                raise PermissionError("User tenant could not be verified")

            if is_failure_write:
                # Failure write: preserve generation, apply conditionally.
                insert_values = dict(
                    tenant_id=effective_tenant,
                    user_id=user_id,
                    plugin_name=plugin_name,
                    is_active=is_active,
                    connected_at=now,
                    disconnected_at=None if is_active else now,
                    auth_failure_reason=auth_failure_reason,
                    last_auth_failure_at=now,
                    connection_generation=0,
                )
                update_set: dict = {
                    "is_active": is_active,
                    "auth_failure_reason": auth_failure_reason,
                    "last_auth_failure_at": now,
                }
                if not is_active:
                    update_set["disconnected_at"] = now
                stmt = (
                    pg_insert(PluginConnection)
                    .values(**insert_values)
                    .on_conflict_do_update(
                        constraint="uq_plugin_connection_tenant_user",
                        set_=update_set,
                        where=(
                            PluginConnection.connection_generation == observed_generation
                            if observed_generation is not None
                            else None
                        ),
                    )
                )
            else:
                # Reconnect or disconnect: increment generation, clear failure fields.
                insert_values = dict(
                    tenant_id=effective_tenant,
                    user_id=user_id,
                    plugin_name=plugin_name,
                    is_active=is_active,
                    connected_at=now if is_active else PluginConnection.connected_at,
                    disconnected_at=None if is_active else now,
                    auth_failure_reason=None,
                    last_auth_failure_at=None,
                    connection_generation=1,
                )
                stmt = (
                    pg_insert(PluginConnection)
                    .values(
                        tenant_id=effective_tenant,
                        user_id=user_id,
                        plugin_name=plugin_name,
                        is_active=is_active,
                        connected_at=now,
                        disconnected_at=None if is_active else now,
                        auth_failure_reason=None,
                        last_auth_failure_at=None,
                        connection_generation=0,
                    )
                    .on_conflict_do_update(
                        constraint="uq_plugin_connection_tenant_user",
                        set_={
                            "is_active": is_active,
                            "connected_at": now if is_active else PluginConnection.connected_at,
                            "disconnected_at": None if is_active else now,
                            "auth_failure_reason": None,
                            "last_auth_failure_at": None,
                            "connection_generation": PluginConnection.connection_generation + 1,
                        },
                    )
                )

            await session.execute(stmt)
            await session.commit()
    except Exception as e:
        logger.error(
            "set_user_connection failed user=%s plugin=%s error_type=%s",
            user_id, plugin_name, type(e).__name__,
        )
        raise


async def read_connection_generation(
    user_id: str, plugin_name: str, tenant_id: str | None = None
) -> int | None:
    """Read the current connection_generation for a plugin before a refresh attempt.

    Returns None if no row exists or on DB error. The caller passes this value
    as observed_generation to set_user_connection on failure so stale writes
    are rejected if a reconnect happened during the refresh.
    """
    try:
        async with AsyncSessionLocal() as session:
            effective_tenant = await _resolve_tenant(session, user_id, tenant_id)
            if not effective_tenant:
                return None
            row = await session.execute(
                select(PluginConnection.connection_generation)
                .where(
                    PluginConnection.tenant_id == effective_tenant,
                    PluginConnection.user_id == user_id,
                    PluginConnection.plugin_name == plugin_name,
                )
            )
            val = row.scalar_one_or_none()
            return int(val) if val is not None else None
    except Exception as e:
        logger.warning(
            "read_connection_generation failed user=%s plugin=%s error_type=%s",
            user_id, plugin_name, type(e).__name__,
        )
        return None
