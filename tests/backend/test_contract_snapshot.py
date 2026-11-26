from __future__ import annotations

import __future__
import ast
import json
from pathlib import Path

from tests.backend.contract_snapshot import assert_backward_compatible, build_contract_snapshot

ROOT = Path(__file__).resolve().parents[2]
BASELINE_PATH = ROOT / "tests/backend/data/api_contract_baseline.json"


def test_api_routes_schemas_and_sse_contract_remain_backward_compatible():
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    current = build_contract_snapshot(ROOT)
    violations = assert_backward_compatible(baseline, current)
    assert not violations, "Backward-compatible contract violations:\n" + "\n".join(violations)
    assert len(baseline["routes"]) == 100
    assert len(current["routes"]) >= len(baseline["routes"])


def test_sse_encoder_keeps_expected_wire_bytes():
    import json as json_module

    path = ROOT / "chat/package/app/handlers/chat_handlers.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_sse_event")
    isolated = ast.Module(body=[function], type_ignores=[])
    ast.fix_missing_locations(isolated)
    namespace = {"json": json_module}
    exec(
        compile(isolated, str(path), "exec", flags=__future__.annotations.compiler_flag),
        namespace,
    )
    encode = namespace["_sse_event"]
    assert encode("answer", {"text": "café", "count": 2}) == b'event: answer\ndata: {"text":"caf\xc3\xa9","count":2}\n\n'
    assert encode("done", None) == b'event: done\ndata: {}\n\n'


def test_sse_encoder_keeps_nested_unicode_wire_bytes():
    import json as json_module

    path = ROOT / "chat/package/app/handlers/chat_handlers.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    function = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_sse_event"
    )
    isolated = ast.Module(body=[function], type_ignores=[])
    ast.fix_missing_locations(isolated)
    namespace = {"json": json_module}
    exec(
        compile(
            isolated, str(path), "exec",
            flags=__future__.annotations.compiler_flag,
        ),
        namespace,
    )
    encode = namespace["_sse_event"]
    assert encode("answer", {"text": "café", "nested": {"items": [1, {"ok": True}], "nil": None}}) == (
        b'event: answer\ndata: {"text":"caf\xc3\xa9","nested":{"items":[1,{"ok":true}],"nil":null}}\n\n'
    )


def test_contract_snapshot_detects_a_real_sse_encoder_mutation(tmp_path):
    from tests.backend.contract_snapshot import _sse_contract

    source_path = ROOT / "chat/package/app/handlers/chat_handlers.py"
    original_source = source_path.read_text(encoding="utf-8")
    assert 'return f"event: {event_type}' in original_source
    mutated_source = original_source.replace(
        'return f"event: {event_type}', 'return f"event={event_type}', 1
    )
    mutated_path = tmp_path / "chat/package/app/handlers/chat_handlers.py"
    mutated_path.parent.mkdir(parents=True)
    mutated_path.write_text(mutated_source, encoding="utf-8")

    baseline_sse = _sse_contract(ROOT)
    changed_sse = _sse_contract(tmp_path)
    baseline = {"routes": [], "router_mounts": [], "models": {}, "sse": baseline_sse}
    current = {"routes": [], "router_mounts": [], "models": {}, "sse": changed_sse}
    violations = assert_backward_compatible(baseline, current)
    assert "Changed SSE encoder implementation" in violations
