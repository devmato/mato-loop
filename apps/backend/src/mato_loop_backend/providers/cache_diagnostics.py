"""Compare completed requests, without retaining material that could be replayed."""

import hashlib
import json
import secrets
import time
from collections import Counter, OrderedDict
from dataclasses import dataclass

from mato_loop_backend.providers.base import (
    PROJECTED_CONTEXT_UPDATE,
    TOOL_DIAGNOSTIC,
    latest_user_message_index,
)

_key = secrets.token_bytes(32)
_recent = OrderedDict()
_ASSISTANT_FIELDS = ("content", "tool_calls", "reasoning_content", "reasoning_details", "block")


@dataclass(frozen=True, slots=True)
class _Sample:
    signature: tuple
    destination: bytes
    checkpoint: object
    last_user: str | None
    request_ref: dict | None
    input_tokens: int | None
    timestamp: float


def _digest(value, *, sort_keys=False):
    wire = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=sort_keys).encode()
    return hashlib.blake2b(wire, digest_size=16, key=_key).digest()


def tool_sources(messages: list[dict]) -> dict[tuple[str, int], dict]:
    """Only record provenance from the already paired projection, never from result text."""
    names = {}
    occurrences = Counter()
    sources = {}
    for row in messages:
        if row.get("role") == "assistant":
            names = {call["id"]: call["name"] for call in row.get("tool_calls") or ()}
        if row.get("role") == "tool" and (key := row.get("tool_call_id")):
            occurrences[key] += 1
            if source := row.get("source_message_id"):
                sources[key, occurrences[key]] = {"messageId": source, "toolName": names.get(key), **row.get(TOOL_DIAGNOSTIC, {})}
    return sources


def note_argument_preparation(difference: dict, messages: list[dict], prepared: list[dict]) -> None:
    """Compare only the affected call across provider preparation, including privacy projection."""
    if not (changes := difference.get("argumentChanges")):
        return
    index = difference["functionCallIndex"] - 1
    calls = []
    for rows in (messages, prepared):
        batch = next((row.get("tool_calls") or () for row in reversed(rows) if row.get("role") == "assistant"), ())
        if index >= len(batch) or batch[index].get("name") != difference["toolName"]:
            return
        if not isinstance(batch[index].get("arguments"), dict):
            return
        calls.append(batch[index])
    before, after = calls
    if not before.get("id") or before["id"] != after.get("id"):
        return
    missing = object()
    difference["providerPreparationChanged"] = [
        key for key in changes if before["arguments"].get(key, missing) != after["arguments"].get(key, missing)
    ]


def fingerprint(body, tool_results=None, *, moving_tail=False, projected_messages=(), details=True):
    # Serializers reuse the projected text objects but may expand one message
    # into several items. Attribute only those exact objects, never parse a
    # source name out of user text. Only the host's fixed label survives here.
    sources = {id(message["content"]): message[PROJECTED_CONTEXT_UPDATE]
               for message in projected_messages if PROJECTED_CONTEXT_UPDATE in message}
    history = body.get("input", body.get("messages", []))
    if moving_tail:
        # Anthropic matches content blocks; adjacent messages of the same role may grow in place.
        history = [{"role": message["role"], "block": {k: v for k, v in block.items() if k != "cache_control"}}
                   for message in history for block in message["content"]]

    occurrences = Counter()

    def item_fingerprint(item):
        kind = item.get('role') or item.get('type') if isinstance(item, dict) else None
        kind = kind if kind in ('user', 'assistant', 'tool', 'system', 'developer', 'function_call',
                                'function_call_output', 'reasoning', 'configuration_update') else 'other'
        if kind == "user":
            text = [item["block"]] if moving_tail else item.get("content")
            if isinstance(text, list) and any(
                isinstance(part, dict) and part.get("type") in ("input_image", "input_audio", "input_file", "image_url", "image", "document")
                for part in text
            ):
                return _digest(item), kind, "media"
            if isinstance(text, list) and len(text) == 1 and isinstance(text[0], dict):
                text = text[0].get("text")
            return _digest(item), kind, sources.get(id(text))
        if details and kind == "assistant":
            # Keep the order-sensitive wire digest. Compare values separately, without
            # retaining arbitrary provider field names or parsing opaque JSON strings.
            fields = {key: _digest(item[key], sort_keys=True) for key in _ASSISTANT_FIELDS if key in item}
            rest = {k: v for k, v in item.items() if k != "role" and k not in fields}
            if rest:
                fields["other"] = _digest(rest, sort_keys=True)
            return _digest(item), kind, fields
        if kind not in {"tool", "function_call_output"}:
            return _digest(item), kind, None
        call_id = item.get("tool_call_id", item.get("call_id"))
        source = None
        if tool_results and isinstance(call_id, str):
            occurrences[call_id] += 1
            source = tool_results.get((call_id, occurrences[call_id]))
        output = item.get("content", item.get("output"))
        return _digest(item), kind, (source, len(output) if isinstance(output, str) else None)

    # Output limits follow each request's input estimate and do not change the cached input.
    return (_digest({k: v for k, v in body.items()
                     if k not in {"input", "messages", "tools", "max_tokens", "max_output_tokens", "max_completion_tokens"}}),
            _digest(body.get("tools")), tuple(map(item_fingerprint, history[:4096])), len(history))


def observe(scope, current, usage, *, request_ref=None, checkpoint=None,
            checkpoint_reason=None, destination=None, messages=(), evicted=0, transport=None):
    """Join observations, never use a cache sample to authorize a continuation."""
    previous = _recent.get(scope)
    user = latest_user_message_index(messages)
    sample = _Sample(current, _digest(destination, sort_keys=True), checkpoint,
                     messages[user].get("source_message_id") if user >= 0 else None,
                     request_ref, usage.get("input_tokens"), time.monotonic())
    _recent[scope] = sample
    _recent.move_to_end(scope)
    if len(_recent) > 128:
        _recent.popitem(last=False)
    reads = usage.get("cached_input_tokens")
    result = {"cacheReadStatus": "missing" if reads is None else "hit" if reads > 0 else "miss"}
    if transport and "inputMode" in transport:
        result["transport"] = {key: transport[key] for key in (
            "transport", "inputMode", "attempt", "reused", "continuationBlockedBy", "checkpointBlockedBy",
            "outputDifference", "replayEncodingChanged",
        ) if key in transport}
    if evicted:
        result["mediaEvictedCount"] = evicted
    if previous is None or sample.destination != previous.destination:
        result["comparison"] = "first-observation" if previous is None else "destination-changed"
        if checkpoint_reason:
            result.update(comparison="compaction", reason=checkpoint_reason)
        return result
    options, tools, items, count = previous.signature
    common = next((i for i, (a, b) in enumerate(zip(items, current[2], strict=False)) if a[0] != b[0]),
                  min(len(items), len(current[2])))
    reason = ("options" if options != current[0] else "tools" if tools != current[1] else
              "history" if common < min(count, 4096) else "sample-limit" if count > 4096 else "append")
    elapsed = round(sample.timestamp - previous.timestamp)
    result.update(comparison=reason, matchingHistoryItems=common, secondsSincePrevious=elapsed)
    if previous.request_ref:
        result["previousRequest"] = previous.request_ref
    if reason == 'history':
        result['previousItemKind'] = items[common][1]
        result['currentItemKind'] = current[2][common][1] if common < len(current[2]) else 'end'
        difference = {"section": "history", "position": common + 1}
        if result['previousItemKind'] == result['currentItemKind'] == 'assistant':
            before, after = items[common][2], current[2][common][2]
            if before is not None and after is not None:
                difference["changedFields"] = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
                difference["keyOrderOnly"] = not difference["changedFields"]
        for side, entries in (("previous", items), ("current", current[2])):
            if common >= len(entries):
                continue
            if entries[common][1] == "user" and entries[common][2]:
                difference[side] = {"contextSource": entries[common][2]}
            elif entries[common][1] in {"tool", "function_call_output"}:
                source, size = entries[common][2]
                difference[side] = {**(source or {}), "characters": size}
        result["firstDifference"] = difference
        if evicted and difference.get("previous", {}).get("contextSource") == "media":
            result["reason"] = "media-eviction"
        elif previous.last_user and sample.last_user and not any(
            message.get("source_message_id") == previous.last_user for message in messages
        ):
            # A different branch or parallel view is not proof of an explicit undo.
            result["reason"] = "turn-not-retained"
    elif reason in {"options", "tools"}:
        result["firstDifference"] = {"section": reason}
    input_tokens, current_tokens = previous.input_tokens, sample.input_tokens
    # A cancelled turn may already have committed a checkpoint without reporting usage.
    if checkpoint_reason or checkpoint is not None and checkpoint != previous.checkpoint:
        result.update(comparison="compaction", reason=checkpoint_reason or "checkpoint-changed")
        reason = "compaction"
    if input_tokens is not None and current_tokens is not None:
        growth = current_tokens - input_tokens
        result["inputTokenDelta"] = growth
        # A full resend is not a cache miss. This is measured overlap, not avoidable cost.
        if reason == "append" and reads is not None and growth >= 0:
            result["uncachedBeyondGrowthTokens"] = max(0, input_tokens - reads)
        reusable = min(input_tokens, current_tokens)
        if reason in {"append", "history"} and reads is not None and elapsed < 300 and reusable >= 8192 and reads < reusable // 2:
            result["warning"] = "low-cache-reuse"
            result["prefixChanged"] = reason != "append"
    return result
