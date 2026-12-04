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


def fingerprint(body):
    history = body.get("input", body.get("messages", []))
    def item_kind(item):
        kind = item.get('role') or item.get('type') if isinstance(item, dict) else None
        return kind if kind in ('user', 'assistant', 'tool', 'system', 'developer', 'function_call', 'function_call_output', 'reasoning') else 'other'
    # Output limits follow each request's input estimate and do not change the cached input.
    return (_digest({k: v for k, v in body.items()
                     if k not in {"input", "messages", "tools", "max_tokens", "max_output_tokens", "max_completion_tokens"}}),
            _digest(body.get("tools")), tuple((_digest(item), item_kind(item)) for item in history[:4096]), len(history))


def observe(scope, current, usage, *, compaction=False):
    previous = _recent.get(scope) if compaction else _recent.pop(scope, None)
    now = time.monotonic()
    if not compaction:
        _recent[scope] = current, usage.get("input_tokens"), now
    if len(_recent) > 128:
        _recent.popitem(last=False)
    if previous is None:
        return {"comparison": "first-observation"}
    (options, tools, items, count), input_tokens, timestamp = previous
    common = next((i for i, (a, b) in enumerate(zip(items, current[2], strict=False)) if a != b), min(len(items), len(current[2])))
    reason = ("options" if options != current[0] else "tools" if tools != current[1] else
              "history" if common < min(count, 4096) else "sample-limit" if count > 4096 else "append")
    reads = usage.get("cached_input_tokens")
    elapsed = round(now - timestamp)
    result = {"comparison": reason, "matchingHistoryItems": common, "secondsSincePrevious": elapsed}
    if compaction:
        result["previousHistoryItems"] = count
        result["toolsUnchanged"] = tools == current[1]
        result["cacheReadStatus"] = "missing" if reads is None else "hit" if reads > 0 else "miss"
    if reason == 'history':
        result['previousItemKind'] = items[common][1]
        result['currentItemKind'] = current[2][common][1] if common < len(current[2]) else 'end'
    if reason in {"append", "history"} and reads is not None and input_tokens and usage.get("input_tokens") and elapsed < 300:
        reusable = min(input_tokens, usage["input_tokens"])
        if reusable >= 8192 and reads < reusable // 2:
            result["warning"] = "low-cache-reuse"
    return result
