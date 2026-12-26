"""Local opt-ins for MCP string parameters. The server cannot add a reference target."""
from __future__ import annotations

from copy import deepcopy
from uuid import UUID

from pydantic import ValidationError

from mato_loop_backend.tools.arguments import ResultDataRef, ResultValueRef
from mato_loop_backend.tools.contracts import ToolResult
from mato_loop_backend.tools.result_refs import integration_result_value

# Exclude URLs, paths, commands, selectors and all untyped or object inputs.
_TARGETS = {
    **dict.fromkeys(("token", "access_token", "refresh_token", "api_key", "password", "ticket"), ResultValueRef),
    **dict.fromkeys(("text", "content", "body", "description", "markdown"), ResultDataRef),
}


def reference_fields(schema: dict, arguments: dict | None = None):
    for name, spec in schema.get("properties", {}).items():
        if name in _TARGETS and isinstance(spec, dict) and spec.get("type") == "string":
            if arguments is None or isinstance(arguments.get(name), dict):
                yield name, _TARGETS[name]


def input_schema(schema: dict, *, offer: bool = False) -> dict:
    """Keep the remote schema intact for final validation after resolution."""
    schema = deepcopy(schema)
    properties = schema.setdefault("properties", {})
    for name, model in reference_fields(schema):
        properties[name] = {"anyOf": [properties[name], model.model_json_schema()]}
    if offer:
        properties["_protect_fields"] = {
            "type": "array", "minItems": 1, "maxItems": 16,
            "items": {"type": "string", "minLength": 1, "maxLength": 128},
            "description": "Extra result field names to replace with run-secret references before storage.",
        }
    return schema


async def resolve_inputs(context, arguments: dict, schema: dict) -> dict | ToolResult:
    from mato_loop_backend.tools.result_data import resolve_result_data

    resolved = dict(arguments)
    for name, model in reference_fields(schema, arguments):
        try:
            item = model.model_validate(arguments[name])
        except ValidationError:
            return ToolResult.error("tool.invalidArguments", field=name)
        if isinstance(item, ResultDataRef):
            value = await resolve_result_data(context, item.data_ref, item.data_path)
        else:
            key = UUID(item.value_ref.removeprefix("run-secret:"))
            value = await integration_result_value(context, key, name)
        if isinstance(value, ToolResult):
            return value
        resolved[name] = value
    return resolved
