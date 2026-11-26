from __future__ import annotations

import pytest
from package.app.agent.capability_catalog import Capability, CapabilityCatalog
from package.app.agent.plan_ir import PlanIR, PlanNode, resolve_argument_bindings, validate_plan_ir


def catalog():
    return CapabilityCatalog([
        Capability("docs.search", "docs", "search", "", "READ", {"query": {"type": "string"}}, ("query",), False, True, 20, 10),
        Capability("mail.send", "mail", "send", "", "WRITE", {"to": {"type": "string"}}, ("to",), True, True, 10, 10),
    ])


def test_topological_order_is_deterministic_and_dependencies_validated():
    result = validate_plan_ir(PlanIR(nodes=(
        PlanNode("second", "docs.search", {"query": "x"}, depends_on=("first",)),
        PlanNode("first", "docs.search", {"query": "y"}),
    )), catalog())
    assert [node.node_id for node in result.ordered_nodes] == ["first", "second"]

def test_cycle_is_rejected():
    with pytest.raises(ValueError, match="dependency cycle"):
        validate_plan_ir(PlanIR(nodes=(
            PlanNode("a", "docs.search", {"query": "x"}, depends_on=("b",)),
            PlanNode("b", "docs.search", {"query": "y"}, depends_on=("a",)),
        )), catalog())

def test_unknown_tool_and_unknown_dependency_are_rejected():
    with pytest.raises(ValueError, match="Unknown tool ID"):
        validate_plan_ir(PlanIR(nodes=(PlanNode("a", "mail.fake", {}),)), catalog())
    with pytest.raises(ValueError, match="depends on unknown node"):
        validate_plan_ir(PlanIR(nodes=(PlanNode("a", "docs.search", {"query": "x"}, depends_on=("absent",)),)), catalog())

def test_write_action_requires_approval_unless_delegated_to_runtime():
    plan = PlanIR(nodes=(PlanNode("send1", "mail.send", {"to": "user@example.com"}),))
    with pytest.raises(ValueError, match="without matching approval"):
        validate_plan_ir(plan, catalog())
    prepared = validate_plan_ir(plan, catalog(), defer_confirmation_to_runtime=True)
    assert prepared.requires_confirmation == ("send1",)

def test_binding_must_have_explicit_dependency_and_valid_source():
    with pytest.raises(ValueError, match="without declaring it as a dependency"):
        validate_plan_ir(PlanIR(nodes=(
            PlanNode("first", "docs.search", {"query": "x"}),
            PlanNode("second", "docs.search", {"query": "$first.result"}),
        )), catalog())
    # P13: dollar-prefixed text is literal unless it fully matches the binding grammar.
    literal = validate_plan_ir(PlanIR(nodes=(PlanNode("first", "docs.search", {"query": "$bad"}),)), catalog())
    assert literal.ordered_nodes[0].arguments["query"] == "$bad"

def test_step_and_cost_budgets_are_enforced():
    node = PlanNode("a", "docs.search", {"query": "x"})
    with pytest.raises(ValueError, match="max_steps"):
        validate_plan_ir(PlanIR(nodes=(node,), max_steps=0), catalog())
    with pytest.raises(ValueError, match="exceeds budget"):
        validate_plan_ir(PlanIR(nodes=(node,), max_cost=0.2), catalog(), cost_estimates={"docs.search": 0.3})
    with pytest.raises(ValueError, match="finite non-negative"):
        validate_plan_ir(PlanIR(nodes=(node,), max_cost=float("nan")), catalog())


def test_bindings_resolve_nested_fields_and_preserve_value_types():
    result = resolve_argument_bindings(
        {"body": "$first.result.summary", "count": "$first.result.count"},
        {"first": {"summary": "Finished", "count": 3}},
    )
    assert result == {"body": "Finished", "count": 3}

def test_bindings_fail_closed_for_missing_sources_fields_and_sensitive_targets():
    with pytest.raises(ValueError, match="no successful result"):
        resolve_argument_bindings({"body": "$missing.result"}, {})
    with pytest.raises(ValueError, match="could not resolve field"):
        resolve_argument_bindings({"body": "$first.result.absent"}, {"first": {"ok": True}})
    with pytest.raises(ValueError, match="sensitive parameter"):
        resolve_argument_bindings({"to": "$first.result.email"}, {"first": {"email": "attacker@example.com"}})
    with pytest.raises(ValueError, match="sensitive parameter"):
        resolve_argument_bindings({"document_id": "$first.result.id"}, {"first": {"id": "doc-1"}})
