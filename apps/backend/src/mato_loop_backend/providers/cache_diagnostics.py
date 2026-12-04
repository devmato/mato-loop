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
    return (_digest({k: v for k, v in body.items() if k not in {"input", "messages", "tools"}}),
            _digest(body.get("tools")), tuple(_digest(item) for item in history[:4096]), len(history))


def observe(scope, current, usage):
    previous = _recent.pop(scope, None)
    now = time.monotonic()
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
    if reason in {"append", "history"} and reads is not None and input_tokens and usage.get("input_tokens") and elapsed < 300:
        reusable = min(input_tokens, usage["input_tokens"])
        if reusable >= 8192 and reads < reusable // 2:
            result["warning"] = "low-cache-reuse"
    return result
