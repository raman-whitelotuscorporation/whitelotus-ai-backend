"""Chat service registration and runtime sanity checks."""

def test_live_plugin_registry_is_registered():
    from package.app.plugins.registry import plugin_registry
    from package.app.plugins.startup import register_all_plugins

    register_all_plugins()
    names = {plugin.name for plugin in plugin_registry.all_plugins}
    assert {"email", "google_cal", "google_drive", "jira", "slack", "teams"} <= names
    assert len(plugin_registry.get_all_tools()) >= 55
