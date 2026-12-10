"""Compare completed requests, without retaining material that could be replayed."""

import hashlib
import json
import secrets
import time
from collections import OrderedDict

_key = secrets.token_bytes(32)
_recent = OrderedDict()


def _digest(value):
    wire = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.blake2b(wire, digest_size=16, key=_key).digest()


def fingerprint(body, tool_results=None, *, moving_tail=False):
    history = body.get("input", body.get("messages", []))
    if moving_tail:
        # Anthropic matches content blocks; adjacent messages of the same role may grow in place.
        history = [{"role": message["role"], "block": {k: v for k, v in block.items() if k != "cache_control"}}
                   for message in history for block in message["content"]]

    def item_fingerprint(item):
        kind = item.get('role') or item.get('type') if isinstance(item, dict) else None
        kind = kind if kind in ('user', 'assistant', 'tool', 'system', 'developer', 'function_call', 'function_call_output', 'reasoning') else 'other'
        if kind not in {"tool", "function_call_output"}:
            return _digest(item), kind, None
        call_id = item.get("tool_call_id", item.get("call_id"))
        source = (tool_results or {}).get(call_id) if isinstance(call_id, str) else None
        output = item.get("content", item.get("output"))
        return _digest(item), kind, (source, len(output) if isinstance(output, str) else None)

    # Output limits follow each request's input estimate and do not change the cached input.
    return (_digest({k: v for k, v in body.items()
                     if k not in {"input", "messages", "tools", "max_tokens", "max_output_tokens", "max_completion_tokens"}}),
            _digest(body.get("tools")), tuple(map(item_fingerprint, history[:4096])), len(history))


def observe(scope, current, usage, *, compaction=False, request_ref=None):
    previous = _recent.get(scope) if compaction else _recent.pop(scope, None)
    now = time.monotonic()
    if not compaction:
        _recent[scope] = current, usage.get("input_tokens"), now, request_ref
    if len(_recent) > 128:
        _recent.popitem(last=False)
    if previous is None:
        return {"comparison": "first-observation"}
    (options, tools, items, count), input_tokens, timestamp, previous_ref = previous
    common = next((i for i, (a, b) in enumerate(zip(items, current[2], strict=False)) if a[0] != b[0]),
                  min(len(items), len(current[2])))
    reason = ("options" if options != current[0] else "tools" if tools != current[1] else
              "history" if common < min(count, 4096) else "sample-limit" if count > 4096 else "append")
    reads = usage.get("cached_input_tokens")
    elapsed = round(now - timestamp)
    result = {"comparison": reason, "matchingHistoryItems": common, "secondsSincePrevious": elapsed}
    if previous_ref:
        result["previousRequest"] = previous_ref
    if compaction:
        result["previousHistoryItems"] = count
        result["toolsUnchanged"] = tools == current[1]
        result["cacheReadStatus"] = "missing" if reads is None else "hit" if reads > 0 else "miss"
    if reason == 'history':
        result['previousItemKind'] = items[common][1]
        result['currentItemKind'] = current[2][common][1] if common < len(current[2]) else 'end'
        difference = {"section": "history", "position": common + 1}
        for side, entries in (("previous", items), ("current", current[2])):
            if common < len(entries) and (details := entries[common][2]) is not None:
                source, size = details
                difference[side] = {**(source or {}), "characters": size}
        result["firstDifference"] = difference
    elif reason in {"options", "tools"}:
        result["firstDifference"] = {"section": reason}
    if reason in {"append", "history"} and reads is not None and input_tokens and usage.get("input_tokens") and elapsed < 300:
        reusable = min(input_tokens, usage["input_tokens"])
        if reusable >= 8192 and reads < reusable // 2:
            result["warning"] = "low-cache-reuse"
            result["prefixChanged"] = reason != "append"
    return result
