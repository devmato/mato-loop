"""Provider-neutral output allocation using estimates, not tokenizer guarantees."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from typing import Any

from mato_loop_backend.providers.base import ProviderError
from mato_loop_backend.settings.models import ModelConfig

IMAGE_INPUT_RESERVE_TOKENS = 2_048
UNKNOWN_INPUT_RESERVE_TOKENS = 8_192
ESTIMATION_POLICY = "serialized-characters-reasoning-usage-v3"


def _validate_tokens(value: int, *, minimum: int = 0) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise ProviderError(
            "Invalid output budget token count", code="provider.configurationInvalid"
        )
    return value


def output_token_limit(model: ModelConfig, requested: int | None = None) -> int | None:
    """Return the minimum present manual, authoritative provider, and helper cap."""
    limits = [
        _validate_tokens(value, minimum=1)
        for value in (model.max_output_tokens, model.discovered_max_output_tokens, requested)
        if value is not None
    ]
    return min(limits) if limits else None


def generation_reserve(model: ModelConfig) -> int:
    """Reserve a useful generation turn, without treating it as the output ceiling."""
    cap = output_token_limit(model)
    return min(2_048, cap) if cap is not None else 2_048


def guarded_input_tokens(estimated_input_tokens: int, measured: int = 0) -> int:
    """Only the unmeasured part of the total needs estimation slack."""
    growth = _validate_tokens(_validate_tokens(estimated_input_tokens) - _validate_tokens(measured))
    return measured + (growth * 11 + 9) // 10


def raw_input_budget(context_capacity: int) -> int:
    """Largest raw estimate whose guarded size fits a nonnegative input capacity.

    Subtract fixed safety and output reserves before calling. The returned budget
    is for raw estimates; only the provider allocation applies the actual slack.
    """
    return _validate_tokens(context_capacity) * 10 // 11


def model_input_capacity(
    model: ModelConfig,
    reserved_output_tokens: int,
    safety_reserve_tokens: int,
    *,
    ratio: float = 1.0,
) -> int:
    capacity = int(model.context_window_tokens * ratio) - reserved_output_tokens
    if model.discovered_max_prompt_tokens is not None:
        capacity = min(capacity, int(model.discovered_max_prompt_tokens * ratio))
    return max(0, capacity - safety_reserve_tokens)


def allocate_output_tokens(
    model: ModelConfig,
    estimated_input_tokens: int,
    *,
    requested: int | None = None,
    reserved_output_tokens: int | None = None,
    safety_reserve_tokens: int = 4_096,
    measured: int = 0,
) -> int:
    """Allocate C - S - guarded I, capped only by present M/H/Q limits.

    Input estimates must not already include proportional slack or fixed safety.
    A requested reserve must fit both the remaining context and output caps.
    """
    cap = output_token_limit(model, requested)
    reserve = (
        min(2_048, cap) if cap is not None else 2_048
    ) if reserved_output_tokens is None else _validate_tokens(reserved_output_tokens)
    guarded_input = guarded_input_tokens(estimated_input_tokens, measured)
    available = (
        _validate_tokens(model.context_window_tokens, minimum=1)
        - _validate_tokens(safety_reserve_tokens)
        - guarded_input
    )
    if (
        model.discovered_max_prompt_tokens is not None
        and guarded_input + safety_reserve_tokens > model.discovered_max_prompt_tokens
    ):
        raise ProviderError("Provider prompt limit exceeded", code="agent.contextWindowExceeded")
    allocated = min(available, cap) if cap is not None else available
    if allocated <= 0 or allocated < reserve:
        raise ProviderError(
            "Insufficient context for the required output reserve",
            code="agent.contextWindowExceeded",
        )
    return allocated


def document_input_tokens(pages: int, characters: int, characters_per_token: float) -> int:
    """PDFs supply a page image as well as text; Office inputs use extracted text."""
    return max(UNKNOWN_INPUT_RESERVE_TOKENS, pages * IMAGE_INPUT_RESERVE_TOKENS + math.ceil(characters / characters_per_token))


def fitting_documents(costs: dict[str, int], budget: int) -> set[str]:
    admitted = set()
    for key, tokens in costs.items():
        if tokens <= budget:
            admitted.add(key)
            budget -= tokens
    return admitted


@dataclass(slots=True, repr=False)
class InputLengths:
    """JSON character counts for one ordered tool projection, never token counts or text."""

    tools: int | None = None
    texts: dict[bytes, int] = field(default_factory=dict)

    def escaped_length(self, text: str) -> int:
        digest = hashlib.sha256(text.encode("utf-8", "surrogatepass")).digest()
        length = self.texts.get(digest)
        if length is None:
            if len(self.texts) >= 1024:
                self.texts.clear()
            length = len(json.dumps(text, ensure_ascii=False)) - 2
            self.texts[digest] = length
        return length


def estimate_request_input_tokens(
    body: dict[str, Any], characters_per_token: float = 4.0,
    *,
    reasoning_token_estimates: dict[int, int] | None = None,
    document_tokens: tuple[int, ...] = (),
    lengths: InputLengths | None = None,
) -> int:
    """Estimate serialized input framing, instructions, tools, and continuation.

    Media payloads are not text. Images reserve 2048 tokens each; audio/video,
    documents without estimates and unknown continuation reserve 8192 each. Responses reasoning uses
    source usage or an estimate based on encrypted length. These are heuristics,
    not upper bounds: duration, tokenization, and server templates are unknown.
    Transport metadata and generation options are deliberately excluded.
    """
    if (
        isinstance(characters_per_token, bool)
        or not isinstance(characters_per_token, (int, float))
        or not math.isfinite(characters_per_token)
        or characters_per_token <= 0
    ):
        raise ProviderError(
            "Invalid input token estimation ratio", code="provider.configurationInvalid"
        )
    # Each serialized document already receives the unknown-input floor below.
    media_reserve = sum(tokens - UNKNOWN_INPUT_RESERVE_TOKENS for tokens in document_tokens)
    # Keep quotes, brackets and all other framing in the ordinary serialization.
    # Add only the omitted interiors, before converting to tokens and rounding once.
    omitted_characters = 0

    def without_payloads(value: Any, opaque_tokens: int | None = None) -> Any:
        nonlocal media_reserve, omitted_characters
        if lengths is not None and type(value) is str and len(value) >= 2048:
            omitted_characters += lengths.escaped_length(value)
            return ""
        if isinstance(value, list):
            return [without_payloads(item) for item in value]
        if not isinstance(value, dict):
            return value
        kind = value.get("type")
        source = value.get("source")
        if kind in ("image_url", "input_image", "image", "input_audio", "video_url", "input_file") or (
            kind == "video" and isinstance(source, dict) and source.get("type") == "base64"
        ) or (
            kind == "file" and isinstance(value.get("file"), dict) and "file_data" in value["file"]
        ) or (
            kind == "document" and isinstance(source, dict) and source.get("media_type") == "application/pdf"
        ):
            media_reserve += (
                IMAGE_INPUT_RESERVE_TOKENS
                if kind in ("image_url", "input_image", "image")
                else UNKNOWN_INPUT_RESERVE_TOKENS
            )
            return {"type": kind}
        opaque_keys = {"encrypted_content"}
        if kind in {"reasoning.encrypted", "redacted_thinking"}:
            opaque_keys.add("data")
        if kind == "thinking":
            opaque_keys.add("signature")
        if any(value.get(key) for key in opaque_keys):
            encrypted = value.get("encrypted_content")
            if type(opaque_tokens) is int and opaque_tokens >= 0:
                media_reserve += opaque_tokens
            elif kind == "reasoning" and isinstance(encrypted, str) and encrypted:
                # Approximate decoded size minus the envelope, as in Codex. The encoded
                # bytes are not prompt text; keep the same framing allowance as usage replay.
                media_reserve += 256 + math.ceil(max(0, len(encrypted) * 3 // 4 - 650) / characters_per_token)
            else:
                media_reserve += UNKNOWN_INPUT_RESERVE_TOKENS
        return {
            key: without_payloads(item)
            for key, item in value.items()
            if key not in opaque_keys
        }

    inputs = {}
    for key, value in body.items():
        if key == "tools":
            if lengths is None:
                inputs[key] = value
            else:
                if lengths.tools is None:
                    lengths.tools = len(json.dumps(value, ensure_ascii=False, separators=(",", ":"))) - 2
                omitted_characters += lengths.tools
                inputs[key] = []
        elif key == "input" and isinstance(value, list):
            inputs[key] = [
                without_payloads(item, (reasoning_token_estimates or {}).get(index))
                for index, item in enumerate(value)
            ]
        elif key in {"messages", "input", "instructions", "system"}:
            inputs[key] = without_payloads(value)
    text = json.dumps(inputs, ensure_ascii=False, separators=(",", ":"))
    return math.ceil((len(text) + omitted_characters) / characters_per_token) + media_reserve
