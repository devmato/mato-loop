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
    preambles: tuple[str, ...] = field(default=(), repr=False)
    _audio_items: set[str] = field(default_factory=set, repr=False)
    result: ProviderResult = field(default_factory=ProviderResult, repr=False)

    @property
    def metadata(self) -> dict[str, str]:
        phase = 'conversation' if self.audio else 'route'
        return {"matoloop_phase": phase, "matoloop_turn": self.event_id}

    def create(self, item_id: str, *, instructions: str, context: str | None = None, declarations: list[dict] | None = None) -> dict:
        response = {
            'conversation': 'auto' if self.audio else 'none', 'metadata': self.metadata,
            'output_modalities': ['audio' if self.audio else 'text'], 'instructions': instructions,
            'max_output_tokens': 1024, 'tools': [{'type': 'function', **tool} for tool in (declarations or self.tools)],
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
            if not self.done:
                self.done = self.unsupported = True
            return True
        if kind == 'response.content_part.added' and self.audio and not self.done:
            if (self.response_id and event.get('response_id') == self.response_id
                    and isinstance(part := event.get('part'), dict) and part.get('type') in ('audio', 'output_audio')):
                item_id = event.get('item_id')
                self._audio_items.add(item_id if isinstance(item_id, str) else '')
            return False  # Playback still needs this event.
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
            if response.get("output_modalities", expected) != expected:
                return False
            if self.response_id:
                return self.done and self.unsupported and response_id == self.response_id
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
            if len(set(self.output_ids)) != len(output):
                self.unsupported = True
                return True
        if self.cancelled or response.get('status') == 'cancelled':
            self.cancelled = True
            return True
        if response.get("status") != "completed":
            self.unsupported = True
            return True
        if not isinstance(output, list) or not output or (not self.audio and len(output) != 1):
            return True
        item = output[-1]
        if self.audio:
            # Only explicitly phased assistant audio may precede the single outcome.
            preambles = tuple(_audio_text(part, 'commentary') for part in output[:-1])
            if not all(text.strip() for text in preambles):
                return True
            self.preambles = preambles
            if speech := _audio_text(item, 'final_answer'):
                self.result = ProviderResult(content=speech)
                return True
            # A call must account for every streamed audio part, even if the
            # final batch omits the corresponding message.
            if not self._audio_items.issubset(self.output_ids[:-1]):
                return True
        if not self.tools and not self.audio:
            match item:
                case {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': str(text)}]}:
                    if item.get('status', 'completed') == 'completed' and item.get('phase') in (None, 'final_answer'):
                        self.result = ProviderResult(content=text)
            return True
        if not self._offered(item) or item.get('phase') is not None or item.get("status", "completed") != "completed":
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


def _audio_text(item: dict, phase: str) -> str:
    match item:
        case {'type': 'message', 'role': 'assistant',
              'content': [{'type': 'output_audio' | 'audio', 'transcript': str(text)}]}:
            actual = 'final_answer' if item.get('phase') is None else item['phase']
            if item.get('status', 'completed') == 'completed' and actual == phase:
                return text
    return ''


def audio_transcript(response: dict) -> str:
    """Exact playback (including consent) never tolerates additional speech."""
    match response:
        case {'status': 'completed', 'output': [item]}:
            return _audio_text(item, 'final_answer')
    return ''


def message(text: str) -> dict:
    return {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': text}]}


def conversation_item(item: dict, **placement) -> dict:
    # Realtime rejects client item IDs longer than 32 characters.
    return {'type': 'conversation.item.create', 'item': {'id': 'item_' + uuid4().hex[:27], **item}, **placement}
