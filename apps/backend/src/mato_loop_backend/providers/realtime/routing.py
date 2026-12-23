"""One out-of-band, text-only response for an existing Realtime audio item."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from uuid import uuid4

from mato_loop_backend.providers.base import ProviderResult, ToolCall


def _unique_fields(pairs: list[tuple]) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Ambiguous voice route")
    return fields


@dataclass(slots=True)
class RouteResponse:
    tools: list[dict]
    event_id: str = field(default_factory=lambda: uuid4().hex)
    response_id: str | None = None
    done: bool = False
    unsupported: bool = False
    result: ProviderResult = field(default_factory=ProviderResult, repr=False)

    @property
    def metadata(self) -> dict[str, str]:
        return {"matoloop_phase": "route", "matoloop_turn": self.event_id}

    def create(self, item_id: str, *, instructions: str, context: str) -> dict:
        return {
            "type": "response.create", "event_id": self.event_id,
            "response": {
                "conversation": "none", "metadata": self.metadata, "output_modalities": ["text"],
                "instructions": instructions, "max_output_tokens": 1024,
                "tools": [{"type": "function", **tool} for tool in self.tools],
                "tool_choice": "required",
                "input": [
                    {"type": "message", "role": "user", "content": [{"type": "input_text", "text": context}]},
                    {"type": "item_reference", "id": item_id},
                ],
            },
        }

    def _offered(self, item: object) -> bool:
        return (isinstance(item, dict) and item.get("type") == "function_call"
                and any(tool["name"] == item.get("name") for tool in self.tools))

    def consume(self, event: dict) -> bool:
        """Leave unrelated events (especially unexpected calls) to the session guard."""
        kind = event.get("type")
        if kind == "error":
            error = event.get("error")
            if not isinstance(error, dict) or error.get("event_id") != self.event_id:
                return False
            self.done = self.unsupported = True
            return True
        if kind in ("response.output_item.added", "response.output_item.done"):
            return bool(self.response_id and event.get("response_id") == self.response_id
                        and self._offered(event.get("item")))
        if kind not in ("response.created", "response.done"):
            return False
        response = event.get("response")
        if not isinstance(response, dict) or response.get("metadata") != self.metadata:
            return False
        response_id = response.get("id")
        if not isinstance(response_id, str) or not 1 <= len(response_id) <= 210:
            return False
        if kind == "response.created":
            if self.response_id or response.get("output_modalities", ["text"]) != ["text"]:
                return False
            self.response_id = response_id
            return True
        if response_id != self.response_id:
            return False
        if self.done:  # A completion after timeout cannot replace the fallback.
            return True
        self.done = True
        if response.get("status") != "completed":
            self.unsupported = True
            return True
        # Publish only complete batches. The controller rejects conflicting calls.
        output = response.get("output")
        if not isinstance(output, list):
            return True
        calls = []
        for item in output:
            if not self._offered(item) or item.get("status", "completed") != "completed":
                return True
            args = item.get("arguments")
            if not isinstance(args, str) or len(args) > 4096:
                return True
            try:
                arguments = json.loads(args, object_pairs_hook=_unique_fields)
            except (ValueError, RecursionError):
                return True
            calls.append(ToolCall(item.get("call_id", ""), item["name"], arguments))
        self.result = ProviderResult(tool_calls=calls)
        return True
