from __future__ import annotations

import __future__
import ast
import json
from pathlib import Path


def test_existing_sse_event_encoder_keeps_exact_wire_framing():
    root = Path(__file__).resolve().parents[2]
    source_path = root / "chat/package/app/handlers/chat_handlers.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    function = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "_sse_event"
    )
    isolated = ast.Module(body=[function], type_ignores=[])
    ast.fix_missing_locations(isolated)
    namespace = {"json": json}
    exec(
        compile(
            isolated, str(source_path), "exec",
            flags=__future__.annotations.compiler_flag,
        ),
        namespace,
    )

    encoded = namespace["_sse_event"]("answer", {"text": "café", "count": 2})
    assert encoded == 'event: answer\ndata: {"text":"café","count":2}\n\n'.encode("utf-8")
    assert namespace["_sse_event"]("done", None) == b'event: done\ndata: {}\n\n'
