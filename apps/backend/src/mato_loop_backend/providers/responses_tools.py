"""Project append-only tool declarations without granting execution rights."""

import hashlib
import json
from typing import Any

from mato_loop_backend.providers.base import ProviderRequest


def _fingerprint(tool: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(tool, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def project_tool_updates(
    request: ProviderRequest, messages: list[dict], execution_disabled_schemas: list[dict[str, Any]],
) -> None:
    active = {tool["name"]: tool for tool in request.tools}
    # Disabled schemas can match a prior declaration, but may never be newly declared.
    candidates = {**{tool["name"]: tool for tool in execution_disabled_schemas}, **active}
    fingerprints = {name: _fingerprint(tool) for name, tool in candidates.items()}
    scope = {**request.continuation_scope, "apiModelId": request.model, "serviceTier": request.service_tier}
    offset = len(request.messages) - len(messages)
    declared: dict[str, str] = {}
    unavailable: set[str] = set()
    initial: list[dict[str, Any]] = []

    def reset() -> None:
        initial.clear()
        declared.clear()
        unavailable.clear()
        request.tool_updates.clear()
        request.tool_availability_updates.clear()

    def append(index: int, tools: dict[str, str], disabled: set[str]) -> None:
        if additions := [candidates[name] for name in tools if name not in declared]:
            request.tool_updates[index] = additions
        removed = [name for name in tools if name in disabled and name not in unavailable]
        restored = [name for name in tools if name in unavailable and name not in disabled]
        notices = []
        if removed:
            notices.append("These tools are no longer available. Do not call them: " + ", ".join(removed) + ".")
        if restored:
            notices.append("These tools are available again: " + ", ".join(restored) + ".")
        if notices:
            request.tool_availability_updates[index] = " ".join(notices)
        declared.update(tools)
        unavailable.clear()
        unavailable.update(disabled)

    for index, message in enumerate(messages):
        if message.get("role") != "assistant" or not message.get("source_message_id"):
            continue
        saved = (message.get("provider_data") or {}).get("responses_tool_configuration")
        pairs = saved.get("tools") if isinstance(saved, dict) and saved.get("scope") == scope else None
        if not isinstance(pairs, list) or not pairs or any(
            not isinstance(pair, list) or len(pair) != 2 or not isinstance(pair[0], str)
            or not isinstance(pair[1], str) or fingerprints.get(pair[0]) != pair[1] for pair in pairs
        ):
            reset()
            continue
        tools = dict(pairs)
        disabled_names = saved.get("unavailable", [])
        if not isinstance(disabled_names, list) or any(
            not isinstance(name, str) or name not in tools for name in disabled_names
        ):
            reset()
            continue
        disabled = set(disabled_names)
        if not initial or saved.get("reset") is not False or not declared.keys() <= tools.keys():
            reset()
            # A continuation without its original declaration (for example after compaction)
            # is not an anchor. Rebuild from the current offer instead of moving a schema.
            if saved.get("reset") is not True or disabled:
                continue
            initial.extend(candidates[name] for name in tools)
            declared.update(tools)
        else:
            append(index + offset, tools, disabled)

    continuing = bool(initial) and (bool(active) or request.tool_choice != "required")
    if continuing:
        request.tools = initial
        append(len(request.messages), {**declared, **{name: fingerprints[name] for name in active}},
               declared.keys() - active.keys())
    else:
        reset()
        declared.update((name, fingerprints[name]) for name in active)
    request.tool_configuration = {
        "scope": scope,
        # JSONB does not preserve object key order; an ordered pair list preserves tool order.
        "tools": [list(pair) for pair in declared.items()],
        "reset": not continuing,
        **({"unavailable": [name for name in declared if name in unavailable]} if unavailable else {}),
    }
