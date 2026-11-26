"""Regression tests for the real _llm_error_message implementation.

The function is compiled from the production source AST to avoid importing the
chat application's unrelated LangChain/runtime dependencies in a focused test.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load_production_mapper():
    source_path = ROOT / "chat/package/app/agent/agent.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    fn = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_llm_error_message"
    )
    module = ast.Module(body=[fn], type_ignores=[])
    ast.fix_missing_locations(module)
    namespace = {"re": re}
    exec(compile(module, str(source_path), "exec"), namespace)
    return namespace["_llm_error_message"]


def test_context_word_alone_is_not_classified_as_message_too_long():
    mapper = _load_production_mapper()
    message = mapper(RuntimeError("context file could not be loaded"))
    assert "too long" not in message.lower()


def test_token_word_alone_is_not_classified_as_message_too_long():
    mapper = _load_production_mapper()
    message = mapper(RuntimeError("missing token while authenticating"))
    assert "too long" not in message.lower()


def test_context_length_error_is_classified_as_message_too_long():
    mapper = _load_production_mapper()
    message = mapper(RuntimeError("maximum context length exceeded"))
    assert "too long" in message.lower()
