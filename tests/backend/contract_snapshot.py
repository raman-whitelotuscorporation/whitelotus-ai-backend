"""Static API-contract extractor used to compare the current tree with an original snapshot.

This intentionally avoids importing service apps, which would require deployment-only DB/OAuth
secrets and external service drivers. It captures route declarations, endpoint signatures,
response declarations, public Pydantic model fields, router mounting declarations, and SSE callsites.
"""
from __future__ import annotations

import ast
import __future__
import hashlib
import json
from pathlib import Path
from typing import Any


ROUTE_METHODS = {"get", "post", "put", "patch", "delete", "options", "head", "api_route", "websocket"}
SCHEMA_ROOTS = ("rest_api/package/app/schemas", "integrations/package/app/handlers", "chat/package/app/handlers", "rag/package/app/handlers", "sharedlib/sharedlib/schemas")
SERVICE_ROOTS = ("rest_api/package/app", "chat/package/app", "integrations/package/app", "rag/package/app")


def _dump(node: ast.AST | None) -> str | None:
    return ast.unparse(node) if node is not None else None


def _literal(node: ast.AST | None) -> Any:
    try:
        return ast.literal_eval(node) if node is not None else None
    except (ValueError, TypeError):
        return _dump(node)


def _route_decorator(decorator: ast.expr) -> dict[str, Any] | None:
    call = decorator if isinstance(decorator, ast.Call) else None
    fn = call.func if call else decorator
    if not isinstance(fn, ast.Attribute) or fn.attr.lower() not in ROUTE_METHODS:
        return None
    router = _dump(fn.value) or "?"
    args = call.args if call else []
    kws = {kw.arg: kw.value for kw in call.keywords if kw.arg} if call else {}
    path_node = args[0] if args else kws.get("path")
    methods: list[str]
    if fn.attr.lower() == "api_route":
        raw = _literal(kws.get("methods"))
        methods = sorted({str(m).upper() for m in raw}) if isinstance(raw, (list, tuple, set)) else ["API_ROUTE"]
    else:
        methods = [fn.attr.upper()]
    return {
        "router": router,
        "path": _literal(path_node),
        "methods": methods,
        "status_code": _literal(kws.get("status_code")),
        "response_model": _dump(kws.get("response_model")),
        "include_in_schema": _literal(kws.get("include_in_schema")),
    }


def _endpoint_signature(function: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, Any]:
    args = function.args
    positional = [*args.posonlyargs, *args.args]
    defaults_start = len(positional) - len(args.defaults)
    output: list[dict[str, Any]] = []
    for index, arg in enumerate(positional):
        if arg.arg in {"self", "cls"}:
            continue
        default = args.defaults[index - defaults_start] if index >= defaults_start else None
        output.append({"name": arg.arg, "type": _dump(arg.annotation), "optional": default is not None})
    for arg, default in zip(args.kwonlyargs, args.kw_defaults):
        output.append({"name": arg.arg, "type": _dump(arg.annotation), "optional": default is not None})
    if args.vararg:
        output.append({"name": "*" + args.vararg.arg, "type": _dump(args.vararg.annotation), "optional": True})
    if args.kwarg:
        output.append({"name": "**" + args.kwarg.arg, "type": _dump(args.kwarg.annotation), "optional": True})
    return {"parameters": output, "return": _dump(function.returns)}



def _return_contract(function: ast.FunctionDef | ast.AsyncFunctionDef) -> dict[str, Any]:
    response_keys: set[str] = set()
    response_statuses: set[int] = set()

    def visit_return_value(value: ast.AST | None) -> None:
        if value is None:
            return
        for subnode in ast.walk(value):
            if isinstance(subnode, ast.Dict):
                for key in subnode.keys:
                    if isinstance(key, ast.Constant) and isinstance(key.value, str):
                        response_keys.add(key.value)
            if isinstance(subnode, ast.Call) and isinstance(subnode.func, ast.Name) and subnode.func.id in {
                "JSONResponse", "HTTPException", "CustomHTTPException", "PlainTextResponse"
            }:
                for kw in subnode.keywords:
                    if kw.arg == "status_code" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, int):
                        response_statuses.add(kw.value.value)

    for node in ast.walk(function):
        if isinstance(node, ast.Return):
            visit_return_value(node.value)
        # Raised response exceptions affect error envelopes and status codes too.
        if isinstance(node, ast.Raise):
            visit_return_value(node.exc)
    return {"response_keys": sorted(response_keys), "response_statuses": sorted(response_statuses)}

def _field_required(value: ast.expr | None) -> bool:
    if value is None:
        return True
    if isinstance(value, ast.Constant) and value.value is Ellipsis:
        return True
    if isinstance(value, ast.Call):
        fn_name = _dump(value.func) or ""
        if fn_name.endswith("Field"):
            default_kw = next((kw.value for kw in value.keywords if kw.arg == "default"), None)
            if default_kw is not None:
                return isinstance(default_kw, ast.Constant) and default_kw.value is Ellipsis
            if value.args:
                return isinstance(value.args[0], ast.Constant) and value.args[0].value is Ellipsis
            return False
    return False


def _is_base_model(node: ast.ClassDef) -> bool:
    return any((_dump(base) or "").split(".")[-1] == "BaseModel" for base in node.bases)


def _schema_models(root: Path) -> dict[str, Any]:
    models: dict[str, Any] = {}
    for relative in SCHEMA_ROOTS:
        base = root / relative
        if not base.exists():
            continue
        for path in sorted(base.rglob("*.py")):
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except (SyntaxError, UnicodeError):
                continue
            for node in tree.body:
                if not isinstance(node, ast.ClassDef) or not _is_base_model(node):
                    continue
                fields: dict[str, Any] = {}
                for child in node.body:
                    if isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name):
                        fields[child.target.id] = {
                            "type": _dump(child.annotation),
                            "required": _field_required(child.value),
                        }
                key = f"{path.relative_to(root).as_posix()}::{node.name}"
                models[key] = {"fields": fields}
    return dict(sorted(models.items()))


def _router_mounts(root: Path) -> list[dict[str, Any]]:
    mounts: list[dict[str, Any]] = []
    for relative in SERVICE_ROOTS:
        base = root / relative
        if not base.exists():
            continue
        for path in sorted(base.rglob("*.py")):
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except (SyntaxError, UnicodeError):
                continue
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                    continue
                func = node.func.attr
                if func == "include_router":
                    router_expr = _dump(node.args[0]) if node.args else None
                    kwargs = {kw.arg: _literal(kw.value) for kw in node.keywords if kw.arg}
                    mounts.append({"module": path.relative_to(root).as_posix(), "router": router_expr, "kwargs": kwargs})
                elif isinstance(node.func.value, ast.Name) and node.func.attr == "APIRouter":
                    kwargs = {kw.arg: _literal(kw.value) for kw in node.keywords if kw.arg}
                    if "prefix" in kwargs:
                        mounts.append({"module": path.relative_to(root).as_posix(), "router_decl": _dump(node.func.value), "kwargs": kwargs})
    return sorted(mounts, key=lambda x: (x.get("module", ""), str(x)))


def _route_declarations(root: Path) -> list[dict[str, Any]]:
    routes: list[dict[str, Any]] = []
    for relative in SERVICE_ROOTS:
        base = root / relative
        if not base.exists():
            continue
        for path in sorted(base.rglob("*.py")):
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except (SyntaxError, UnicodeError):
                continue
            for node in tree.body:
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for decorator in node.decorator_list:
                    route = _route_decorator(decorator)
                    if route is None:
                        continue
                    routes.append({
                        "module": path.relative_to(root).as_posix(),
                        "function": node.name,
                        **route,
                        **_endpoint_signature(node),
                        **_return_contract(node),
                    })
    return sorted(routes, key=lambda r: (r["module"], r["function"], str(r["methods"]), str(r["path"])))


def _sse_contract(root: Path) -> dict[str, Any]:
    path = root / "chat/package/app/handlers/chat_handlers.py"
    if not path.exists():
        return {}
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    encoder = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_sse_event"), None)
    callsites: list[dict[str, Any]] = []

    class Visitor(ast.NodeVisitor):
        def visit_Call(self, node: ast.Call) -> None:
            if isinstance(node.func, ast.Name) and node.func.id == "_sse_event":
                event = _literal(node.args[0]) if node.args else None
                payload = node.args[1] if len(node.args) > 1 else None
                keys = sorted(str(k.value) for k in payload.keys if isinstance(k, ast.Constant)) if isinstance(payload, ast.Dict) else ["<dynamic-payload>"]
                callsites.append({"event": event, "payload_keys": keys})
            self.generic_visit(node)
    Visitor().visit(tree)
    encoder_sha256 = _sse_encoder_behavior_sha256(encoder) if encoder else ""
    return {
        "encoder_sha256": encoder_sha256,
        "callsites": callsites,
        "documented_events": ["status", "document_selector", "token", "error", "done"],
    }


def _sse_encoder_behavior_sha256(encoder: ast.FunctionDef) -> str:
    """Fingerprint wire behaviour, not Python's version-specific AST dump."""
    isolated = ast.Module(body=[encoder], type_ignores=[])
    ast.fix_missing_locations(isolated)
    namespace: dict[str, Any] = {"json": json}
    code = compile(
        isolated,
        "<sse-encoder-contract>",
        "exec",
        flags=__future__.annotations.compiler_flag,
    )
    exec(code, namespace)
    encode = namespace["_sse_event"]
    probes = [
        ("answer", {"text": "café", "nested": {"items": [1, {"ok": True}], "nil": None}}),
        ("done", None),
    ]
    frames: list[bytes] = []
    for event_name, payload in probes:
        try:
            frames.append(encode(event_name, payload))
        except Exception as exc:  # noqa: BLE001 -- fingerprint any encoder failure.
            frames.append(f"!{type(exc).__name__}:{exc}".encode("utf-8", errors="replace"))
    return hashlib.sha256(b"\x00".join(frames)).hexdigest()


def build_contract_snapshot(root: Path) -> dict[str, Any]:
    return {
        "routes": _route_declarations(root),
        "router_mounts": _router_mounts(root),
        "models": _schema_models(root),
        "sse": _sse_contract(root),
    }


def assert_backward_compatible(baseline: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """Return contract violations; added routes and optional fields are permitted."""
    issues: list[str] = []
    baseline_routes = {(r["module"], r["function"], tuple(r["methods"]), str(r["path"])): r for r in baseline["routes"]}
    current_routes = {(r["module"], r["function"], tuple(r["methods"]), str(r["path"])): r for r in current["routes"]}
    for key, old in baseline_routes.items():
        new = current_routes.get(key)
        if new is None:
            issues.append(f"Removed/changed route: {key}")
            continue
        if old.get("status_code") != new.get("status_code"):
            issues.append(f"Changed status_code on {key}")
        if old.get("response_model") != new.get("response_model"):
            issues.append(f"Changed response_model on {key}")
        missing_response_keys = set(old.get("response_keys", [])) - set(new.get("response_keys", []))
        if missing_response_keys:
            issues.append(f"Removed response key(s) {sorted(missing_response_keys)} on {key}")
        missing_statuses = set(old.get("response_statuses", [])) - set(new.get("response_statuses", []))
        if missing_statuses:
            issues.append(f"Removed response status(es) {sorted(missing_statuses)} on {key}")
        new_params = {p["name"]: p for p in new["parameters"]}
        for old_param in old["parameters"]:
            param = new_params.get(old_param["name"])
            if param is None:
                issues.append(f"Removed parameter {old_param['name']} on {key}")
            elif param["type"] != old_param["type"] or param["optional"] != old_param["optional"]:
                issues.append(f"Changed parameter contract {old_param['name']} on {key}")
        for new_param in new["parameters"]:
            if new_param["name"] not in {p["name"] for p in old["parameters"]} and not new_param["optional"]:
                issues.append(f"Added required parameter {new_param['name']} on {key}")
    old_mounts = {str(item) for item in baseline.get("router_mounts", [])}
    new_mounts = {str(item) for item in current.get("router_mounts", [])}
    for mount in sorted(old_mounts - new_mounts):
        issues.append(f"Removed/changed router mount: {mount}")
    for model_name, old_model in baseline.get("models", {}).items():
        new_model = current.get("models", {}).get(model_name)
        if new_model is None:
            issues.append(f"Removed response/request model: {model_name}")
            continue
        new_fields = new_model.get("fields", {})
        for name, old_field in old_model.get("fields", {}).items():
            field = new_fields.get(name)
            if field is None:
                issues.append(f"Removed schema field {model_name}.{name}")
            elif field != old_field:
                issues.append(f"Changed schema field {model_name}.{name}")
        old_field_names = set(old_model.get("fields", {}))
        for name, field in new_fields.items():
            if name not in old_field_names and field.get("required", True):
                issues.append(f"Added required schema field {model_name}.{name}")
    if baseline.get("sse", {}).get("encoder_sha256") != current.get("sse", {}).get("encoder_sha256"):
        issues.append("Changed SSE encoder implementation")
    # Existing SSE callsites must remain in the same order; optional event/data additions are allowed.
    old_calls = baseline.get("sse", {}).get("callsites", [])
    new_calls = current.get("sse", {}).get("callsites", [])
    cursor = 0
    for old_call in old_calls:
        while cursor < len(new_calls) and new_calls[cursor] != old_call:
            cursor += 1
        if cursor >= len(new_calls):
            issues.append(f"Removed/reordered SSE callsite: {old_call}")
            break
        cursor += 1
    return issues
