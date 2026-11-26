from __future__ import annotations

import pytest
from package.app.agent.capability_catalog import CapabilityCatalog
from package.app.plugins.base import ToolCategory, ToolDefinition


class FakePlugin:
    name = "example"

    def get_tools(self):
        return [
            ToolDefinition(
                name="lookup", description="Find a record", category=ToolCategory.READ,
                params={
                    "query": {"type": "string"},
                    "filters": {
                        "type": "object", "additionalProperties": False,
                        "properties": {"active": {"type": "boolean"}},
                        "required": ["active"],
                    },
                    "ids": {"type": "array", "items": {"type": "integer"}},
                },
                required_params=["query"],
            ),
            ToolDefinition(
                name="update", description="Update a record", category=ToolCategory.WRITE,
                params={"record_id": {"type": "string"}}, required_params=["record_id"],
                requires_confirmation=True,
            ),
        ]


class FakeRegistry:
    all_plugins = [FakePlugin()]


def test_every_registered_tool_is_reachable_by_catalog_id():
    catalog = CapabilityCatalog.from_registry(FakeRegistry())
    declared = {f"{plugin.name}.{tool.name}" for plugin in FakeRegistry.all_plugins for tool in plugin.get_tools()}
    assert {item.tool_id for item in catalog.all()} == declared
    assert all(catalog.get(tool_id) is not None for tool_id in declared)


def test_catalog_rejects_extra_arguments_and_nested_schema_errors():
    catalog = CapabilityCatalog.from_registry(FakeRegistry())
    errors = catalog.validate_arguments(
        "example.lookup",
        {"query": 12, "filters": {"active": "yes", "injected": True}, "ids": [1, "2"], "unexpected": 1},
        allow_missing_required=False,
    )
    assert any("Unsupported argument 'unexpected'" in error for error in errors)
    assert any("query must be string" in error for error in errors)
    assert any("filters.active must be boolean" in error for error in errors)
    assert any("filters.injected is not allowed" in error for error in errors)
    assert any("ids[1] must be integer" in error for error in errors)


def test_write_capabilities_are_marked_for_confirmation():
    catalog = CapabilityCatalog.from_registry(FakeRegistry())
    write = catalog.get("example.update")
    assert write is not None
    assert write.category == "WRITE"
    assert write.requires_confirmation is True


def test_duplicate_catalog_ids_are_rejected():
    from package.app.agent.capability_catalog import Capability
    cap = Capability("example.lookup", "example", "lookup", "", "READ", {}, (), False, False, 1, 1)
    with pytest.raises(ValueError, match="Duplicate capability ID"):
        CapabilityCatalog([cap, cap])


def test_prompt_catalog_stays_valid_and_keeps_every_tool_under_tight_soft_budget():
    from package.app.agent.capability_catalog import Capability
    many = [
        Capability(f"p.tool_{i}", "p", f"tool_{i}", "very long description " * 10, "READ",
                   {"query": {"type": "string", "description": "parameter text " * 10}}, (), False, True, 20, 30)
        for i in range(40)
    ]
    rendered = CapabilityCatalog(many).prompt_text(max_chars=200)
    import json
    decoded = json.loads(rendered)
    assert len(decoded) == 40
    assert {item["tool_id"] for item in decoded} == {f"p.tool_{i}" for i in range(40)}


def test_null_is_rejected_when_schema_is_not_nullable():
    catalog = CapabilityCatalog.from_registry(FakeRegistry())
    errors = catalog.validate_arguments("example.lookup", {"query": None}, allow_missing_required=False)
    assert any("query must be string" in error for error in errors)
