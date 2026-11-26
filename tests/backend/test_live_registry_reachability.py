from __future__ import annotations

import json

from package.app.agent.capability_catalog import CapabilityCatalog
from package.app.agent.plan_ir import PlanIR, PlanNode, validate_plan_ir
from package.app.plugins.registry import plugin_registry
from package.app.plugins.startup import register_all_plugins


def _sample_value(schema: object) -> object:
    if not isinstance(schema, dict):
        return "example"
    if isinstance(schema.get("enum"), list) and schema["enum"]:
        return schema["enum"][0]
    if "default" in schema:
        return schema["default"]
    kind = schema.get("type", "string")
    if isinstance(kind, list):
        kind = next((value for value in kind if value != "null"), "string")
    if kind == "string":
        return "example"
    if kind == "integer":
        return max(0, int(schema.get("minimum", 0)))
    if kind == "number":
        return max(0.0, float(schema.get("minimum", 0)))
    if kind == "boolean":
        return False
    if kind == "array":
        item_schema = schema.get("items", {"type": "string"})
        return [_sample_value(item_schema) for _ in range(int(schema.get("minItems", 0)))]
    if kind == "object":
        properties = schema.get("properties", {}) or {}
        return {
            key: _sample_value(properties[key])
            for key in schema.get("required", [])
            if key in properties
        }
    return "example"


def test_every_live_registered_tool_is_selectable_through_plan_validation():
    # Import and register the real six plugin classes; this is deliberately not a fake registry.
    register_all_plugins()
    registered_tools = {
        f"{plugin.name}.{definition.name}"
        for plugin in plugin_registry.all_plugins
        for definition in plugin.get_tools()
    }
    catalog = CapabilityCatalog.from_registry(plugin_registry)
    catalog_ids = {item.tool_id for item in catalog.all()}
    assert catalog_ids == registered_tools
    assert len(registered_tools) > 0

    rendered = json.loads(catalog.prompt_text(max_chars=1))
    assert {item["tool_id"] for item in rendered} == registered_tools

    reachable: set[str] = set()
    for capability in catalog.all():
        args = {
            name: _sample_value(spec)
            for name, spec in capability.parameters.items()
            if name in capability.required
        }
        validated = validate_plan_ir(
            PlanIR(nodes=(PlanNode("tool_call", capability.tool_id, args),), max_steps=1, max_cost=12),
            catalog,
            approved_node_ids=("tool_call",),
        )
        assert len(validated.ordered_nodes) == 1
        assert validated.ordered_nodes[0].tool_id == capability.tool_id
        assert not catalog.validate_arguments(capability.tool_id, args, allow_missing_required=False)
        reachable.add(capability.tool_id)

    print(f"LIVE_REGISTRY_REACHABILITY={len(reachable)}/{len(registered_tools)}")
    assert reachable == registered_tools
