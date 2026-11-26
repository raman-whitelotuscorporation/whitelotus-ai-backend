"""Capability-declared identifier provenance and human-readable action targets.

This module never routes natural-language requests. Identifier fields, resource
kinds, and provider result aliases are declared by each registered ToolDefinition
(or its JSON Schema extensions) and carried with result evidence.
"""
from __future__ import annotations

import json
import re
from typing import Any, Iterable

from package.app.agent.capability_catalog import Capability

_TITLE_KEYS = (
    "subject", "title", "summary", "name", "displayName", "display_name",
    "filename", "source", "text", "preview",
)


def identifier_params(capability: Capability | None) -> dict[str, str]:
    """Return identifier parameter -> declared entity type for one capability."""
    if capability is None:
        return {}
    declared = dict(capability.entity_params or {})
    result: dict[str, str] = {}
    for name, spec in capability.parameters.items():
        key = str(name)
        schema = spec if isinstance(spec, dict) else {}
        if schema.get("x-identifier") is False or schema.get("x-pagination-token") is True or schema.get("x-pagination-state") is True:
            continue
        entity_type = str(declared.get(key) or schema.get("x-entity-type") or "").strip()
        if entity_type and schema.get("x-identifier") is not False:
            result[key] = entity_type
        elif schema.get("x-identifier") is True or key.endswith(("_id", "_ids", "_key")):
            # Enforce fail-closed metadata for identifier-shaped mutation targets.
            # A missing entity type cannot be silently treated as grounded.
            result[key] = ""
    return result


def _scalars(value: Any) -> list[str]:
    if isinstance(value, dict):
        return []
    if isinstance(value, (list, tuple, set)):
        return [part for child in value for part in _scalars(child)]
    if value is None or isinstance(value, bool):
        return []
    text = str(value).strip()
    if not text:
        return []
    # A scalar provider ID is indivisible. Only actual JSON arrays are expanded;
    # splitting commas/semicolons inside strings can manufacture false matches.
    return [text]


def _normalise(text: str) -> str:
    return str(text or "").strip().lstrip("#@").casefold()


def _contains_exact_identifier(haystack: str, value: Any) -> bool:
    """Match an exact identifier or multi-word entity phrase with boundaries.

    Human-readable entity queries (people, projects, files, events and channels)
    commonly contain spaces. Treating each whitespace token independently made
    "Malhar Bhatt" appear ungrounded even when that exact phrase was in the user
    message, preventing the provider directory resolver from running. Phrase
    matching is exact and boundary-aware: it does not accept a substring inside
    a longer word and does not perform fuzzy matching.
    """
    needle = re.sub(r"\s+", " ", _normalise(value)).strip()
    if not needle:
        return False
    corpus = re.sub(r"\s+", " ", str(haystack or "").casefold()).strip()
    if re.search(rf"(?<![\w]){re.escape(needle)}(?![\w])", corpus):
        return True
    # Compatibility fallback for values surrounded by unusual punctuation.
    # Punctuation meaningful inside provider IDs remains part of the token.
    for token in re.findall(r"\S+", corpus):
        candidate = token.strip("\"'`()[]{}<>,;.!?")
        if _normalise(candidate) == needle:
            return True
    return False


def ungrounded_values(value: Any, haystack: str) -> list[str]:
    """Values not explicitly present as complete identifiers in the user's text."""
    return [part for part in _scalars(value) if _normalise(part) and not _contains_exact_identifier(haystack, part)]


def serialize_corpus(parts: Iterable[Any]) -> str:
    chunks: list[str] = []
    for part in parts:
        if part is None:
            continue
        if isinstance(part, str):
            chunks.append(part)
        else:
            try:
                chunks.append(json.dumps(part, ensure_ascii=False, default=str))
            except (TypeError, ValueError):
                chunks.append(str(part))
    return "\n".join(chunks).casefold()


def ledger_rows(memory: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Saved rows tagged with the exact plugin and entity types that produced them."""
    rows: list[dict[str, Any]] = []
    for entry in (memory or {}).get("call_ledger") or []:
        if not isinstance(entry, dict):
            continue
        plugin = str(entry.get("plugin") or "")
        tool_id = str(entry.get("tool_id") or "")
        entity_types = list(entry.get("entity_types") or [])
        for item in entry.get("page_items") or entry.get("all_page_items") or []:
            if isinstance(item, dict):
                rows.append({
                    **item,
                    "_source_plugin": plugin,
                    "_source_tool_id": tool_id,
                    "_source_entity_types": entity_types,
                    "_source_category": str(entry.get("category") or "").upper(),
                    "_source_current_turn": False,
                    "_source_call_id": str(entry.get("call_id") or ""),
                    "_source_turn_id": entry.get("turn_id"),
                    "_source_updated_at": str(entry.get("updated_at") or ""),
                })
    return rows


def envelope_rows(
    envelopes: Iterable[dict[str, Any]], catalog: Any = None,
) -> list[dict[str, Any]]:
    """Current-turn rows extracted using each registered result contract.

    `items` is the normalized default result collection. A provider with a
    different response shape declares `result_schema["x-row-collections"]`;
    there is no second provider/tool-name lookup table here.
    """
    rows: list[dict[str, Any]] = []
    for envelope in envelopes:
        if not isinstance(envelope, dict) or envelope.get("status") not in {"success", "partial"}:
            continue
        data = envelope.get("data")
        if not isinstance(data, dict):
            continue
        meta = envelope.get("metadata") if isinstance(envelope.get("metadata"), dict) else {}
        plugin = str(
            envelope.get("_provenance_plugin")
            or meta.get("plugin")
            or envelope.get("source_id")
            or ""
        )
        tool_id = f"{plugin}.{envelope.get('tool') or meta.get('tool') or ''}".rstrip(".")
        provenance = {
            "_source_plugin": plugin,
            "_source_tool_id": tool_id,
            "_source_entity_types": list(envelope.get("_provenance_entity_types") or []),
            "_source_category": str(envelope.get("_provenance_category") or "").upper(),
            "_source_current_turn": True,
        }
        tool_name = str(envelope.get("tool") or meta.get("tool") or "")
        capability = catalog.get(f"{plugin}.{tool_name}") if catalog and plugin and tool_name else None
        result_schema = capability.result_schema if capability is not None else None
        envelope_fields = envelope.get("_provenance_result_collection_fields")
        declared_fields = (
            envelope_fields if isinstance(envelope_fields, list)
            else result_schema.get("x-row-collections") if isinstance(result_schema, dict) else None
        )
        collection_fields = tuple(
            str(name) for name in declared_fields
            if isinstance(name, str) and name
        ) if isinstance(declared_fields, list) and declared_fields else ("items",)
        found = False
        for key in collection_fields:
            collection = data.get(key)
            if isinstance(collection, list):
                rows.extend({**row, **provenance} for row in collection if isinstance(row, dict))
                found = True
        if not found:
            rows.append({**data, **provenance})
    return rows


def _parameter_id_fields(parameter: str, capability: Capability) -> set[str]:
    """Use exact result aliases declared alongside the target parameter schema."""
    declared = (capability.entity_id_fields or {}).get(parameter, ())
    if declared:
        return {str(value) for value in declared if str(value)}
    schema = capability.parameters.get(parameter)
    schema_fields = schema.get("x-id-fields") if isinstance(schema, dict) else None
    if isinstance(schema_fields, list) and schema_fields:
        return {str(value) for value in schema_fields if str(value)}
    # Generic `id` is not a safe fallback: it may identify an unrelated
    # nested resource. The capability must declare the producer's exact aliases.
    return set()


def _rows_contain_parameter(
    rows: Iterable[dict[str, Any]], parameter: str, value: Any, capability: Capability,
) -> bool:
    """Require every ID in a scalar/list argument to have typed row provenance."""
    wanted = {_normalise(part) for part in _scalars(value) if _normalise(part)}
    if not wanted:
        return False
    fields = _parameter_id_fields(parameter, capability)
    matched: set[str] = set()
    for row in rows:
        for field in fields:
            current = row.get(field)
            if current is not None:
                candidate = _normalise(str(current))
                if candidate in wanted:
                    matched.add(candidate)
    return wanted.issubset(matched)


def _row_contains_parameter(row: dict[str, Any], parameter: str, value: Any, capability: Capability) -> bool:
    return _rows_contain_parameter((row,), parameter, value, capability)


def grounding_errors(
    arguments: dict[str, Any],
    capability: Capability | None,
    *,
    user_text: str,
    result_text: str = "",
    result_rows: Iterable[dict[str, Any]] | None = None,
) -> list[str]:
    """Require identifiers to be user-provided or supported by typed provider rows.

    Mutations require every target identifier to be present in structured evidence
    from the same provider and declared resource type. A prior successful WRITE may
    establish the identity of a resource it created; a failed, unknown or destructive
    result may not. Selected identifier parameters can explicitly permit an exact
    user-supplied provider ID through their registered JSON-Schema extension.
    """
    if capability is None:
        return []
    errors: list[str] = []
    category = str(capability.category).upper()
    rows = [row for row in (result_rows or []) if isinstance(row, dict)]
    provider_rows = [
        row for row in rows
        if str(row.get("_source_plugin") or "") == capability.plugin
        and str(row.get("_source_category") or "").upper() in {"READ", "WRITE"}
    ]

    for name, entity_type in identifier_params(capability).items():
        if name not in arguments or arguments[name] in (None, "", []):
            continue
        declared = capability.parameters.get(name)
        if isinstance(declared, dict) and "default" in declared and arguments[name] == declared["default"]:
            continue
        from_user = not ungrounded_values(arguments[name], user_text)
        typed_provider_rows = [
            row for row in provider_rows
            if not entity_type or entity_type in {str(v) for v in row.get("_source_entity_types") or []}
        ]
        from_provider_rows = _rows_contain_parameter(
            typed_provider_rows, name, arguments[name], capability,
        )
        if not from_user and not from_provider_rows:
            errors.append(
                f"The value for '{name}' is not supported by the user's message or a structured "
                f"result from {capability.plugin}. Use an appropriate READ capability to locate it, "
                "or ask the user for its exact identifier; never infer an identifier from a display name."
            )
            continue
        user_supplied_identifier_allowed = bool(
            isinstance(declared, dict)
            and declared.get("x-allow-user-supplied-identifier") is True
            and from_user
        )
        if category in {"WRITE", "DESTRUCTIVE"} and not from_provider_rows and not user_supplied_identifier_allowed:
            if not entity_type:
                errors.append(
                    f"'{name}' has no declared resource type. The plugin must declare entity_params "
                    "and result provenance before this mutation can be prepared."
                )
            elif from_user:
                # A user-provided display name/email is a lookup query, not a
                # provider identifier. Defer it to the deterministic executor,
                # which must resolve it through a registered READ capability and
                # fail closed if no unique provider identity is returned.
                continue
            else:
                errors.append(
                    f"'{name}' must match every target identifier in a structured READ result of type "
                    f"'{entity_type}' from {capability.plugin} before this mutation can be prepared."
                )
        elif category in {"WRITE", "DESTRUCTIVE"} and from_provider_rows and not user_supplied_identifier_allowed:
            current_read_rows = [
                row for row in typed_provider_rows
                if row.get("_source_current_turn") is True
                and str(row.get("_source_category") or "").upper() == "READ"
            ]
            current_read_matches = _rows_contain_parameter(
                current_read_rows, name, arguments[name], capability,
            )
            if not current_read_matches:
                # A capability may declare a mandatory preflight READ. In that
                # case the target may pass planning-time grounding only because
                # the executor will perform and verify that exact READ before it
                # can stage the immutable action. Historical evidence alone never
                # authorises the mutation.
                preflight_map = (capability.preflight_read or {}).get("arguments") or {}
                preflight_sources = {str(source) for source in preflight_map.values()}
                if name in preflight_sources:
                    continue
                errors.append(
                    f"'{name}' was not verified by a current READ result from {capability.plugin}. "
                    f"Use a current READ capability for resource type '{entity_type}' with that exact ID, "
                    "then retry the mutation using the fresh typed result."
                )
    return errors


def _row_matches(row: dict[str, Any], wanted: set[str], capability: Capability) -> bool:
    fields = {
        field
        for parameter in identifier_params(capability)
        for field in _parameter_id_fields(parameter, capability)
    }
    return any(
        value is not None and _normalise(str(value)) in wanted
        for field in fields for value in (row.get(field),)
    )


def target_label(arguments: dict[str, Any], capability: Capability | None, rows: Iterable[dict[str, Any]]) -> str:
    """Human-readable target label found in a typed provider result row."""
    if capability is None:
        return ""
    wanted = {
        _normalise(part)
        for name in identifier_params(capability)
        for part in _scalars(arguments.get(name))
        if _normalise(part)
    }
    if not wanted:
        return ""
    for row in rows:
        if not isinstance(row, dict):
            continue
        if str(row.get("_source_plugin") or "") != capability.plugin:
            continue
        row_types = {str(value) for value in row.get("_source_entity_types") or []}
        target_matches = any(
            (not entity_type or entity_type in row_types)
            and _row_contains_parameter(row, name, arguments.get(name), capability)
            for name, entity_type in identifier_params(capability).items()
            if name in arguments and arguments.get(name) not in (None, "", [])
        )
        if not target_matches:
            continue
        for key in _TITLE_KEYS:
            value = row.get(key)
            if value is not None and str(value).strip():
                return " ".join(str(value).split())[:160]
    return ""
