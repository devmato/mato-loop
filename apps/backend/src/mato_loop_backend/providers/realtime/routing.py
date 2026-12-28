"""Correlate a single host-requested Realtime response, never execute a call."""

from __future__ import annotations

import json
import re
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
    audio: bool = True
    event_id: str = field(default_factory=lambda: uuid4().hex)
    response_id: str | None = None
    done: bool = False
    unsupported: bool = False
    cancelled: bool = False
    output_ids: tuple[str, ...] = ()
    result: ProviderResult = field(default_factory=ProviderResult, repr=False)

    @property
    def metadata(self) -> dict[str, str]:
        phase = 'conversation' if self.audio else 'route'
        return {"matoloop_phase": phase, "matoloop_turn": self.event_id}

    def create(self, item_id: str, *, instructions: str, context: str | None = None) -> dict:
        response = {
            'conversation': 'auto' if self.audio else 'none', 'metadata': self.metadata,
            'output_modalities': ['audio' if self.audio else 'text'], 'instructions': instructions,
            'max_output_tokens': 1024, 'tools': [{'type': 'function', **tool} for tool in self.tools],
            'tool_choice': ('auto' if self.audio else 'required') if self.tools else 'none',
        }
        if context is not None:
            response['input'] = [message(context), {'type': 'item_reference', 'id': item_id}]
        return {'type': 'response.create', 'event_id': self.event_id, 'response': response}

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
            expected = ["audio" if self.audio else "text"]
            if self.response_id or response.get("output_modalities", expected) != expected:
                return False
            self.response_id = response_id
            return True
        if response_id != self.response_id:
            return False
        if self.done:  # A completion after timeout cannot replace the fallback.
            return True
        self.done = True
        output = response.get('output')
        if self.audio and isinstance(output, list):
            self.output_ids = tuple(item['id'] for item in output if isinstance(item, dict)
                                    and isinstance(item.get('id'), str) and 1 <= len(item['id']) <= 210)
            if len(self.output_ids) != len(output):
                self.unsupported = True
                return True
        if self.cancelled or response.get('status') == 'cancelled':
            self.cancelled = True
            return True
        if response.get("status") != "completed":
            self.unsupported = True
            return True
        # A mixed response, partial call or second action is never an instruction.
        if not isinstance(output, list) or len(output) != 1:
            return True
        item = output[0]
        if self.audio and (speech := audio_transcript(response)):
            self.result = ProviderResult(content=speech)
            return True
        if not self.tools and not self.audio:
            match item:
                case {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': str(text)}]}:
                    if item.get('status', 'completed') == 'completed':
                        self.result = ProviderResult(content=text)
            return True
        if not self._offered(item) or item.get("status", "completed") != "completed":
            return True
        args, call_id = item.get('arguments'), item.get('call_id', '')
        if (not isinstance(args, str) or len(args) > 4096 or not isinstance(call_id, str)
                or self.audio and not re.fullmatch(r'[A-Za-z0-9_-]{1,210}', call_id)):
            return True
        try:
            arguments = json.loads(args, object_pairs_hook=_unique_fields)
        except (ValueError, RecursionError):
            return True
        self.result = ProviderResult(tool_calls=[ToolCall(call_id, item['name'], arguments)])
        return True


def audio_transcript(response: dict) -> str:
    """Use only the final assistant message, never transcript deltas or tool arguments."""
    match response:
        case {'status': 'completed', 'output': [{'type': 'message', 'role': 'assistant',
              'content': [{'type': 'output_audio' | 'audio', 'transcript': str(text)}]} as item]}:
            if item.get('status', 'completed') == 'completed':
                return text
    return ''


def message(text: str) -> dict:
    return {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': text}]}


def conversation_item(item: dict, **placement) -> dict:
    # Realtime rejects client item IDs longer than 32 characters.
    return {'type': 'conversation.item.create', 'item': {'id': 'item_' + uuid4().hex[:27], **item}, **placement}
