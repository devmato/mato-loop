"""Project trusted, positional reasoning changes without rewriting the request prefix."""

from __future__ import annotations

from typing import Any

from mato_loop_backend.providers.base import CONFIGURATION_MARKER, HOST_RUNTIME_CONTEXT
from mato_loop_backend.settings.models import ReasoningEffort


def reasoning_configuration(
    messages: list[dict[str, Any]], scope: dict[str, str | None], effort: ReasoningEffort,
) -> tuple[ReasoningEffort, dict[int, str], dict[str, Any]]:
    """Use source indices, including dispatch markers; only a new change uses the tail."""
    configurations = []
    base = effort
    for index in reversed(range(len(messages))):
        message = messages[index]
        if message.get("role") != "assistant":
            continue
        provider_data = message.get("provider_data") or {}
        if not isinstance(provider_data, dict):
            break
        saved = provider_data.get("reasoning_configuration")
        # A dispatch marker is authoritative even when no assistant text survived.
        # Other host deliveries can have source IDs but are not model responses.
        if (not message.get(CONFIGURATION_MARKER) and saved is None
                and not provider_data.get("continuation_scope")
                and (not message.get("source_message_id") or message.get(HOST_RUNTIME_CONTEXT))):
            continue
        if not isinstance(saved, dict) or saved.get("scope") != scope:
            # Model/auth/privacy changes start a new lineage, never revive an older one.
            break
        try:
            previous = ReasoningEffort(saved["effort"])
            base = ReasoningEffort(saved["baseEffort"])
        except (KeyError, ValueError, TypeError):
            break
        configurations.append((index, previous))
    current = base
    updates = {}
    # A reply repeats its dispatch snapshot. Emit only the first transition.
    for index, previous in reversed(configurations):
        if previous != current:
            updates[index] = previous.value
            current = previous
    if current != effort:
        updates[len(messages)] = effort.value
    return base, updates, {"scope": scope, "baseEffort": base.value, "effort": effort.value}
