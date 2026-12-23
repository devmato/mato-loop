"""Audio conversation hints. No agent tools, permission decisions or work arguments."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable

from pydantic import Field, create_model
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.privacy import PseudonymizationError, RequestPseudonymizer
from mato_loop_backend.providers.adapters import supports_native_media
from mato_loop_backend.providers.base import ProviderError, ProviderMediaInput
from mato_loop_backend.providers.realtime.routing import RouteResponse
from mato_loop_backend.providers.realtime.settings import ADAPTER_TYPES
from mato_loop_backend.settings.models import (
    LlmProviderConfig,
    ModelCapability,
    ModelConfig,
    ModelInputModality,
)
from mato_loop_backend.voice import controller

_TRANSCRIBE = """
Transcribe only this audio verbatim in its original language. Preserve corrections, conditions and negations. If unclear, leave transcript empty."""
_AUDIO_TOOLS = {
    name: create_model(f'Audio{schema.__name__}', __base__=schema, __doc__=schema.__doc__,
                       transcript=(str, Field(max_length=16_000)))
    for name, schema in controller.VOICE_TOOLS.items()
}


def supports_realtime(model: ModelConfig, provider: LlmProviderConfig) -> bool:
    """Custom deployment names can declare audio input explicitly."""
    return bool(
        provider.adapter_type in ADAPTER_TYPES and provider.id == model.provider_id and model.supports_tools
        and ModelCapability.REALTIME_AUDIO in model.capabilities
        and (ModelInputModality.AUDIO in model.input_modalities or re.fullmatch(
            r"gpt-realtime(?:-mini|-(?:1\.5|2|2\.1))?(?:-\d{4}-\d{2}-\d{2})?", model.model_id, re.I,
        ))
    )


class RealtimeRouter:
    """Single-flight sideband routing, driven by the existing WebSocket reader."""

    def __init__(self) -> None:
        self._response: RouteResponse | None = None
        self._turn: tuple[str, str] | None = None
        self._deadline = 0.0

    @property
    def timeout(self) -> float | None:
        if self._response and not self._response.done:
            return max(0.0, self._deadline - time.monotonic())
        return None

    def expire(self) -> bool:
        if not self._response or self._response.done:
            return False
        self._response.done = self._response.unsupported = True
        return True

    async def request(
        self, send: Callable[[dict], Awaitable[None]], item_id: str, text: str, *,
        history: list[tuple[str, str]], pseudonymize: bool, context: dict | None = None,
        schema=None, instructions=controller.CONVERSE,
    ) -> bool:
        """True keeps the final transcript at the head of the VAD queue."""
        turn = (item_id, text.strip())
        if self._response:
            if self._response.unsupported:
                return False
            if not self._response.done or turn == self._turn:
                return not self._response.done
        if not turn[1] or len(text) > 16_000:
            return False
        data = controller.conversation_input(history, context)
        if pseudonymize:
            data = await asyncio.to_thread(RequestPseudonymizer().protect_text, data)
        self._turn = turn
        self._titles = controller.bound_titles(context)
        self._schemas = {'respond': schema} if schema else controller.VOICE_TOOLS
        self._response = RouteResponse(controller.tool_specs(self._schemas))
        self._deadline = time.monotonic() + controller._TIMEOUT
        await send(self._response.create(item_id, instructions=instructions, context=data))
        return True

    def consume(self, event: dict) -> bool:
        return bool(self._response and self._response.consume(event))

    def take(self, item_id: str, text: str):
        response = self._response
        if not response or not response.done:
            return None
        if response.unsupported:
            # Keep correlation for late events. Never turn unclassified speech into work.
            self._turn = None
            return controller.Respond(action='reply', reply='Die Audioauswertung ist ausgefallen. Bitte starte das Gespräch neu.')
        if self._turn != (item_id, text.strip()):
            return None
        self._turn = None
        self._response = None
        route = controller.parse_route(response.result, self._schemas)
        return (route and controller.validated_tool(route, text, self._titles)) or controller._CLARIFY


async def audio_turn(
    db: AsyncSession, *, wav: bytes, history: list[tuple[str, str]], context: dict | None = None, **target,
) -> tuple[str, controller.VoiceTool] | None:
    """The returned text is model-authored. Require independent ASR before any work or control."""
    model, provider = target['model'], target['provider']
    if (not wav or provider.id != model.provider_id or ModelCapability.CHAT not in model.capabilities
            or not model.supports_tools or not supports_native_media(provider, model, ModelInputModality.AUDIO)):
        return None
    try:
        route = await controller.complete(
            db, **target, instructions=controller.CONVERSE + _TRANSCRIBE, route=_AUDIO_TOOLS,
            text=controller.conversation_input(history, context),
            media_inputs=[ProviderMediaInput(1, wav, 'audio/wav', 'audio')],
        )
    except (ProviderError, PseudonymizationError):
        return None
    if route is None:
        return None
    text = route.transcript.strip()
    decision = controller.validated_tool(route, text, controller.bound_titles(context))
    if not decision or not any(c.isalnum() for c in text) or controller._MARKER_PREFIX in text or controller.protected(text):
        return None
    return text, decision
