"""
Plugin Startup — registers all plugins at application boot.

Called from chat/package/app/main.py on startup.

To add a new plugin:
  1. Create plugins/yourplugin/plugin.py implementing BasePlugin
  2. Import and register it here — that's all.
"""
from __future__ import annotations
import asyncio
import logging
from package.app.plugins.registry import plugin_registry
from package.app.plugins.email.plugin        import EmailPlugin
from package.app.plugins.google_cal.plugin   import GoogleCalPlugin
from package.app.plugins.google_drive.plugin import GoogleDrivePlugin
from package.app.plugins.jira.plugin         import JiraPlugin
from package.app.plugins.slack.plugin        import SlackPlugin
from package.app.plugins.teams.plugin        import TeamsPlugin
from package.app.plugins.knowledge_base.plugin import KnowledgeBasePlugin

logger = logging.getLogger(__name__)

HEALTH_CHECK_INTERVAL = 60  # seconds

_health_task: asyncio.Task | None = None


def register_all_plugins() -> None:
    """Register all plugins. Called once at startup."""
    plugin_registry.register(EmailPlugin())
    plugin_registry.register(GoogleCalPlugin())
    plugin_registry.register(GoogleDrivePlugin())
    plugin_registry.register(JiraPlugin())
    plugin_registry.register(SlackPlugin())
    plugin_registry.register(TeamsPlugin())
    plugin_registry.register(KnowledgeBasePlugin())
    logger.info(
        "plugins_registered count=%d names=%s",
        len(plugin_registry.all_plugins),
        [p.name for p in plugin_registry.all_plugins],
    )


async def check_all_plugins() -> None:
    """Ping only configured plugins to warm up connectivity cache."""
    for plugin in plugin_registry.all_plugins:
        if not plugin.is_configured():
            logger.info("plugin_health name=%s skipped=not_configured", plugin.name)
            continue
        connected = await plugin_registry.check_connectivity(plugin.name)
        logger.info("plugin_health name=%s connected=%s", plugin.name, connected)


async def _health_check_loop() -> None:
    """Background loop: re-ping only configured plugins every HEALTH_CHECK_INTERVAL seconds."""
    while True:
        await asyncio.sleep(HEALTH_CHECK_INTERVAL)
        for plugin in plugin_registry.all_plugins:
            # Skip plugins with no credentials configured — avoids noisy 401/not_authed logs
            if not plugin.is_configured():
                continue
            connected = await plugin_registry.check_connectivity(plugin.name)
            logger.info("plugin_health name=%s connected=%s", plugin.name, connected)


def start_health_check_loop() -> None:
    """Spawn the background health-check task. Call after register_all_plugins()."""
    global _health_task
    _health_task = asyncio.ensure_future(_health_check_loop())
    logger.info("plugin_health_loop started interval=%ds", HEALTH_CHECK_INTERVAL)


def stop_health_check_loop() -> None:
    """Cancel the background health-check task. Call on shutdown."""
    global _health_task
    if _health_task and not _health_task.done():
        _health_task.cancel()
        logger.info("plugin_health_loop stopped")
