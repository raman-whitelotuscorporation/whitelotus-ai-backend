from __future__ import annotations

from sharedlib.tenant_scope import normalize_tenant_id, scoped_resource_key, tenant_matches
from package.app.plugins.ratelimit import rate_limit_key
from package.app.agent.hybrid_reasoning import (
    build_hybrid_comparison_packet,
    contains_document_operation,
    required_document_selection_count,
    single_document_comparison_notice,
)


def test_hybrid_packet_labels_document_and_integration_sources_separately():
    packet = build_hybrid_comparison_packet(
        question="Compare the policy with the latest Slack decision",
        document_analysis="Retention is 90 days [D1].",
        document_citations=[
            {"doc_id": "doc-a", "source": "Retention policy.pdf", "pages": [2, 3], "citation_eligible": True},
            {"doc_id": "doc-b", "source": "Archive addendum.pdf", "pages": [1], "citation_eligible": True},
        ],
        plugin_results=[
            {"source_id": "slack", "tool": "search_messages", "status": "success", "data": {"text": "The team agreed to 60 days."}},
        ],
    )
    assert [item["label"] for item in packet["documents"]] == ["D1", "D2"]
    assert [item["label"] for item in packet["integrations"]] == ["P1"]
    assert packet["source_legend"][0]["type"] == "document"
    assert packet["source_legend"][-1]["type"] == "integration"
    assert "every material factual claim inline" in packet["instructions"]


def test_hybrid_packet_omits_ineligible_or_failed_sources():
    packet = build_hybrid_comparison_packet(
        question="compare",
        document_analysis="One source available.",
        document_citations=[
            {"doc_id": "bad", "source": "Unindexed.pdf", "citation_eligible": False},
            {"doc_id": "good", "source": "Policy.pdf", "citation_eligible": True},
        ],
        plugin_results=[
            {"source_id": "jira", "tool": "search_issues", "status": "error", "data": "must not be cited"},
            {"source_id": "slack", "tool": "search_messages", "status": "partial", "data": {"items": []}},
        ],
    )
    assert [item["label"] for item in packet["documents"]] == ["D1"]
    assert [item["label"] for item in packet["integrations"]] == ["P1"]
    assert all("must not be cited" not in item["data_json"] for item in packet["integrations"])


def test_hybrid_packet_bounds_provider_payloads():
    packet = build_hybrid_comparison_packet(
        question="show summary",
        document_analysis="summary",
        document_citations=[],
        plugin_results=[{"source_id": "drive", "tool": "search", "status": "success", "data": "x" * 10_000}],
    )
    assert len(packet["integrations"][0]["data_json"]) <= 7_030
    assert "content bounded" in packet["integrations"][0]["data_json"]


def test_one_document_compare_is_explicitly_intra_document():
    note = single_document_comparison_notice("compare", 1)
    assert "intra-document comparison" in note
    assert "one usable document" in note
    assert "cross-document differences" in note
    assert "non-document source" in note


def test_multi_document_and_non_compare_have_no_single_document_warning():
    assert single_document_comparison_notice("compare", 2) == ""
    assert single_document_comparison_notice("summarize", 1) == ""


def test_tenant_scope_keys_are_isolated_by_tenant_user_and_resource():
    baseline = scoped_resource_key("agent:session", "tenant-a", "user-1", "session-1")
    assert baseline != scoped_resource_key("agent:session", "tenant-b", "user-1", "session-1")
    assert baseline != scoped_resource_key("agent:session", "tenant-a", "user-2", "session-1")
    assert baseline != scoped_resource_key("agent:session", "tenant-a", "user-1", "session-2")


def test_tenant_identity_hints_fail_closed_when_mismatched():
    assert normalize_tenant_id(None) == "default"
    assert tenant_matches(None, "tenant-a")
    assert tenant_matches("tenant-a", "tenant-a")
    assert not tenant_matches("tenant-b", "tenant-a")
    assert not tenant_matches("tenant-a", None)


def test_rate_limit_key_isolated_by_tenant_for_same_user_and_tool():
    first = rate_limit_key("tenant-a", "same-user", "email", "gmail_query")
    second = rate_limit_key("tenant-b", "same-user", "email", "gmail_query")
    assert first != second
    assert "tenant-a" in first
    assert "same-user" in first


def test_hybrid_synthesis_detection_does_not_depend_on_selected_tool_order():
    envelopes = [
        {"source_type": "PLUGIN", "tool": "search_messages", "status": "success"},
        {"source_type": "DOCUMENT", "tool": "document_operation", "status": "success"},
    ]
    assert contains_document_operation(envelopes)
    assert not contains_document_operation([
        {"source_type": "DOCUMENT", "tool": "search_knowledge_base", "status": "success"},
        {"source_type": "DOCUMENT", "tool": "document_operation", "status": "error"},
    ])


def test_hybrid_document_comparison_requires_one_document_not_two():
    assert required_document_selection_count("compare", "library", has_non_document_source=True) == 1
    assert required_document_selection_count("compare", "multiple", has_non_document_source=False) == 2
    assert required_document_selection_count("summarize", "single", has_non_document_source=False) == 1
