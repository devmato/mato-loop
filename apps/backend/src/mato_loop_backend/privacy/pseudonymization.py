from __future__ import annotations

import copy
import hmac
import json
import re
import secrets
from collections import OrderedDict
from collections.abc import Callable
from functools import lru_cache
from sys import getsizeof
from threading import Lock
from typing import Any

from detect_secrets.core.scan import scan_line
from detect_secrets.plugins.keyword import KeywordDetector
from detect_secrets.settings import transient_settings
from presidio_analyzer import EntityRecognizer, RecognizerResult
from presidio_analyzer.predefined_recognizers import (
    CreditCardRecognizer,
    EmailRecognizer,
    IbanRecognizer,
    IpRecognizer,
)

_PROTECTION_CACHE_MAX_BYTES = 16 * 1024 * 1024
_SESSION_PROTECTION_CACHE_MAX_BYTES = 64 * 1024 * 1024
READBACK_LIMIT = "_matoloopProtectedReadbackLimit"


class ProtectionCache:
    def __init__(self, max_bytes: int = _PROTECTION_CACHE_MAX_BYTES) -> None:
        self._entries: OrderedDict[
            tuple[bytes, str, str | None], tuple[str, dict[str, str], tuple[tuple[int, int], ...], int]
        ] = OrderedDict()
        self._size_bytes = 0
        self._lock = Lock()
        self._max_bytes = max_bytes

    def get(self, key: tuple[bytes, str, str | None]) -> tuple[str, dict[str, str], tuple[tuple[int, int], ...]] | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                self._entries.move_to_end(key)
                return entry[:3]
        return None

    def store(
        self, key: tuple[bytes, str, str | None], protected: str, originals: dict[str, str],
        spans: tuple[tuple[int, int], ...],
    ) -> None:
        # Allow for containers and conservatively count shared strings twice.
        size = (256 + sum(getsizeof(value) for value in (*key, protected)) + getsizeof(originals)
                + getsizeof(spans) + sum(getsizeof(span) + sum(map(getsizeof, span)) for span in spans)
                 + sum(getsizeof(marker) + getsizeof(original) for marker, original in originals.items()))
        if size > self._max_bytes:
            return
        with self._lock:
            previous = self._entries.pop(key, None)
            if previous is not None:
                self._size_bytes -= previous[-1]
            while self._size_bytes + size > self._max_bytes:
                _, oldest = self._entries.popitem(last=False)
                self._size_bytes -= oldest[-1]
            self._entries[key] = (protected, originals, spans, size)
            self._size_bytes += size


_SESSION_PROTECTION_CACHE = ProtectionCache(_SESSION_PROTECTION_CACHE_MAX_BYTES)


def shared_protection_cache() -> ProtectionCache:
    return _SESSION_PROTECTION_CACHE


_SECRET_SCAN_LOCK = Lock()
_MARKER_PATTERN = re.compile(r"\[\[MLP_.*?(?:\]\]|$)", re.DOTALL)
_TRANSMITTED_MARKER_PATTERN = re.compile(r"\[\[MLP_[A-F0-9]{32}\]\]")
_NIL_COMPARISON = re.compile(r"(?:==|!=)[ \t]+(?P<literal>nil)(?=[ \t]*(?:$|&&|\|\||[),}]))")
_PHONE_LABEL = r"(?:tel\.?|telephone|telefon(?:nummer)?|phone(?:[ _-]?number)?|mobile?|rufnummer)"
_PHONE_SPACE = r"[ \t\u00a0]"
_PHONE_GROUP = (
    rf"(?:{_PHONE_SPACE}?\([0-9]{{1,6}}\)|[- /\t\u00a0][0-9]{{1,15}}|(?<=\))[0-9]{{1,15}})"
)
_PHONE_VALUE = rf"(?:\+?[0-9]{{1,15}}|\([0-9]{{1,6}}\)){_PHONE_GROUP}{{0,6}}"
_PHONE_EXTENSION = rf"(?:{_PHONE_SPACE}+(?:ext\.?|x|durchwahl){_PHONE_SPACE}*[0-9]{{1,6}})?"
_PHONE_END = r"(?![\w+-]|[./][0-9]|[ /\t\u00a0]+[0-9])"
_PHONE_TEXT = re.compile(
    rf"(?<![\w+])(?:{_PHONE_LABEL}{_PHONE_SPACE}*(?:['\"]{_PHONE_SPACE}*)?[:=]{_PHONE_SPACE}*['\"]?"
    rf"(?P<labelled>{_PHONE_VALUE})|(?P<international>\+[1-9][0-9]{{0,2}}{_PHONE_GROUP}{{1,6}}))"
    rf"{_PHONE_EXTENSION}{_PHONE_END}",
    re.IGNORECASE,
)
_PHONE_FIELD = re.compile(_PHONE_LABEL, re.IGNORECASE)
_PHONE_FIELD_VALUE = re.compile(rf"{_PHONE_SPACE}*(?P<number>{_PHONE_VALUE}){_PHONE_EXTENSION}{_PHONE_SPACE}*", re.IGNORECASE)
_SECRET_SCAN_SETTINGS = {
    "plugins_used": [
        {"name": name}
        for name in (
            "ArtifactoryDetector",
            "AWSKeyDetector",
            "AzureStorageKeyDetector",
            "BasicAuthDetector",
            "CloudantDetector",
            "DiscordBotTokenDetector",
            "GitHubTokenDetector",
            "GitLabTokenDetector",
            "IbmCloudIamDetector",
            "IbmCosHmacDetector",
            "JwtTokenDetector",
            "MailchimpDetector",
            "NpmDetector",
            "OpenAIDetector",
            "PrivateKeyDetector",
            "PypiTokenDetector",
            "SendGridDetector",
            "SlackDetector",
            "SoftlayerDetector",
            "SquareOAuthDetector",
            "StripeDetector",
            "TelegramBotTokenDetector",
            "TwilioKeyDetector",
        )
    ],
    "filters_used": [],
}


class PseudonymizationError(RuntimeError):
    pass


class UnresolvedPrivacyPlaceholder(PseudonymizationError):
    def __init__(self, *, malformed: bool) -> None:
        super().__init__("privacy.pseudonymizationFailed")
        self.reason = "malformed" if malformed else "unknownToRequest"


@lru_cache(maxsize=1)
def _recognizers() -> tuple[EntityRecognizer, ...]:
    try:
        return (
            CreditCardRecognizer(supported_language="de"),
            EmailRecognizer(supported_language="de"),
            IbanRecognizer(supported_language="de"),
            IpRecognizer(supported_language="de"),
        )
    except Exception as exc:
        raise PseudonymizationError("privacy.pseudonymizationUnavailable") from exc


def _expand_private_key_span(text: str, start: int, end: int) -> tuple[int, int]:
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    if line_end < 0:
        line_end = len(text)
    header = text[line_start:line_end].strip()

    if header.startswith("-----BEGIN ") and header.endswith("-----"):
        label = header[len("-----BEGIN ") : -len("-----")]
        end_marker = f"-----END {label}-----"
        block_end = text.find(end_marker, line_end)
        if block_end >= 0:
            return line_start, block_end + len(end_marker)

    if header.startswith("PuTTY-User-Key-File-"):
        block_end = text.find("\nPrivate-MAC:", line_end)
        if block_end >= 0:
            mac_end = text.find("\n", block_end + 1)
            return line_start, len(text) if mac_end < 0 else mac_end

    return start, end


def _secret_results(text: str) -> list[RecognizerResult]:
    results: list[RecognizerResult] = []
    offset = 0
    keyword_detector = KeywordDetector()
    with _SECRET_SCAN_LOCK, transient_settings(_SECRET_SCAN_SETTINGS):
        for line_with_ending in text.splitlines(keepends=True):
            line = line_with_ending.rstrip("\r\n")
            potentials = list(scan_line(line))
            potentials.extend(keyword_detector.analyze_line(filename="message.yaml", line=line))
            for potential in potentials:
                secret = potential.secret_value
                if not secret:
                    continue
                # Exempt only bare nil comparisons, not assignments on the same line.
                skip = ()
                if secret == "nil" and potential.type == keyword_detector.secret_type:
                    skip = {offset + match.start("literal") for match in _NIL_COMPARISON.finditer(line)}
                position = 0
                while (position := line.find(secret, position)) >= 0:
                    start = offset + position
                    position += len(secret)
                    if start in skip:
                        continue
                    end = start + len(secret)
                    if potential.type == "Private Key":
                        start, end = _expand_private_key_span(text, start, end)
                    results.append(
                        RecognizerResult(
                            entity_type="SECRET",
                            start=start,
                            end=end,
                            score=1.0,
                        )
                    )
            offset += len(line_with_ending)
    return results


def contains_secret(text: str) -> bool:
    """Check source text before using it as a spoken fallback."""
    return bool(_secret_results(text))


def _analyze(text: str) -> list[RecognizerResult]:
    results = _secret_results(text)
    for recognizer in _recognizers():
        current = recognizer.analyze(
            text=text,
            entities=recognizer.supported_entities,
            nlp_artifacts=None,
        )
        results.extend(result for result in current if result.score >= 0.45)
    return results


def _phone_results(text: str, field_name: str | None) -> list[RecognizerResult]:
    # Prefer explicit labels or a visibly formatted international dialling code.
    results = []
    field_match = (_PHONE_FIELD_VALUE.fullmatch(text)
                   if field_name and _PHONE_FIELD.fullmatch(field_name) else None)
    for match in (field_match,) if field_match else _PHONE_TEXT.finditer(text):
        group = match.lastgroup
        number = match[group]
        # A formatted international short number can have as few as six digits.
        minimum_digits = 6 if number.startswith("+") else 7
        if not minimum_digits <= sum(char.isdecimal() for char in number) <= 15:
            continue
        # A single dash without any other formatting also matches signed arithmetic.
        if group == "international" and ("/" in number or re.fullmatch(r"\+[0-9]+-[0-9]+", number)):
            continue
        results.append(RecognizerResult(
            entity_type="PHONE_NUMBER", start=match.start(group), end=len(text.rstrip()) if field_match else match.end(),
            score=0.4,
        ))
    return results


class RequestPseudonymizer:
    _marker_instruction = (
        "Host privacy placeholders are opaque values. Copy every placeholder exactly and "
        "unchanged in answers and tool arguments; never interpret, abbreviate, or reformat it. "
        "Never create a new privacy placeholder. Only use placeholders that already appear "
        "in the input."
    )

    def __init__(
        self, *, key: bytes | None = None,
        protection_cache: ProtectionCache | None = None,
    ) -> None:
        # Restoration is request-local; a shared cache is keyed by an HMAC of this key.
        self._key = key if key is not None else secrets.token_bytes(32)
        self._originals: dict[str, str] = {}
        self._protection_cache = protection_cache
        self._protection_cache_key = None

    def new_request(self) -> RequestPseudonymizer:
        return RequestPseudonymizer(key=self._key, protection_cache=self._protection_cache)

    def for_restoration(self) -> RequestPseudonymizer:
        restored = RequestPseudonymizer(key=self._key)
        restored._originals = self._originals.copy()
        return restored

    @property
    def max_marker_length(self) -> int:
        return len(self.marker_prefix) + 32 + 2

    @property
    def marker_prefix(self) -> str:
        return "[[MLP_"

    def replay_scope_id(self) -> str:
        return hmac.digest(self._key, b"matoloop:privacy-replay-scope:v1", "sha256")[:16].hex()

    def retain_transmitted(self, body: dict[str, Any]) -> None:
        """Discard restoration authority for fields omitted by the transport serializer."""
        if not self._originals:
            return
        body = dict(body)
        if "input" in body:
            body["input"] = [item for item in body["input"] if item.get("type") != "reasoning"]
        if "messages" in body:
            body["messages"] = [
                {
                    key: [block for block in value if block.get("type") not in {"thinking", "redacted_thinking"}]
                    if key == "content" and isinstance(value, list) else value
                    for key, value in message.items() if key not in {"reasoning_details", "reasoning_content"}
                }
                for message in body["messages"]
            ]
        transmitted = set(_TRANSMITTED_MARKER_PATTERN.findall(json.dumps(body, ensure_ascii=False)))
        self._originals = {
            marker: original for marker, original in self._originals.items()
            if marker in transmitted
        }

    def protect_messages(
        self, messages: list[dict[str, Any]], *, replay_scope: dict[str, Any] | None = None,
        replay_fields: tuple[str, ...] = (),
    ) -> list[dict[str, Any]]:
        try:
            protected = copy.deepcopy(messages)
            replayed_system = None
            for message in protected:
                if message.pop("_host_replayed_context", False):
                    if message.get("role") == "system":
                        replayed_system = message
                    current = message.pop("_host_current_context_text", None)
                    if isinstance(current, str):
                        wire, originals, _ = self._protect_text(current, None)
                        if message is replayed_system:
                            wire += f"\n\n{self._marker_instruction}"
                        if wire == message["content"]:
                            self._originals.update(originals)
                    continue
                content = message.get("content")
                readback_limit = message.pop(READBACK_LIMIT, None)
                if isinstance(content, str):
                    if message.get("role") == "tool":
                        try:
                            value = json.loads(content)
                        except ValueError:
                            message["content"] = self.protect_text(content)
                        else:
                            # Store decoded originals so tool arguments restore real newlines, not JSON escapes.
                            if readback_limit is not None:
                                value = self._protect_readback(value, readback_limit)
                            else:
                                value = self.protect_value(value, protect_keys=True)
                            message["content"] = json.dumps(value, ensure_ascii=False)
                    else:
                        message["content"] = self.protect_text(content)
                if message.get("role") != "assistant":
                    # Only assistant messages can carry executable calls. Omitted arguments
                    # must not activate a raw marker supplied elsewhere in this request.
                    message.pop("tool_calls", None)
                tool_calls = message.get("tool_calls")
                if isinstance(tool_calls, list):
                    for call in tool_calls:
                        if isinstance(call, dict) and "arguments" in call:
                            call["arguments"] = self.protect_value(call["arguments"])
                saved = message.pop("provider_data", None)
                # Only replay state returned for this already-protected destination may pass unchanged.
                if message.get("role") == "assistant" and replay_scope and isinstance(saved, dict) and saved.get("continuation_scope") == replay_scope:
                    message["provider_data"] = {key: saved[key] for key in replay_fields if key in saved}
                    message["provider_data"]["continuation_scope"] = replay_scope
            system_message = next(
                (
                    message
                    for message in protected
                    if message.get("role") == "system"
                    and isinstance(message.get("content"), str)
                ),
                None,
            )
            if system_message is None:
                protected.insert(0, {"role": "system", "content": self._marker_instruction})
            elif system_message is not replayed_system:
                system_message["content"] += f"\n\n{self._marker_instruction}"
            return protected
        except PseudonymizationError:
            raise
        except Exception as exc:
            raise PseudonymizationError("privacy.pseudonymizationFailed") from exc

    def protect_value(self, value: Any, *, protect_keys: bool = False) -> Any:
        if isinstance(value, str):
            return self.protect_text(value)
        if isinstance(value, list):
            return [self.protect_value(item, protect_keys=protect_keys) for item in value]
        if isinstance(value, dict):
            return {(self.protect_text(key) if protect_keys else key):
                    self.protect_text(item, field_name=key) if isinstance(item, str)
                    else self.protect_value(item, protect_keys=protect_keys) for key, item in value.items()}
        return value

    def restore_value(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.restore_text(value)
        if isinstance(value, list):
            return [self.restore_value(item) for item in value]
        if isinstance(value, dict):
            return {key: self.restore_value(item) for key, item in value.items()}
        return value

    def protect_text(self, text: str, *, field_name: str | None = None) -> str:
        protected, originals, _ = self._protect_text(text, field_name)
        self._originals.update(originals)
        return protected

    def checked_excerpt(self, text: str, field: str, head: int, tail: int, separator: str) -> str | None:
        """Return source text only if protecting it again gives exactly the safe excerpt.

        Use the full field for detection. Neither pass grants restoration authority;
        the actual request will scan only the retained fields with its own key.
        """
        if self.marker_prefix in text:
            return None
        protected, _, spans = self._protect_text(text, field)
        end = len(text) - tail
        wire_head, wire_end = head, end
        for start, stop in spans:
            delta = self.max_marker_length - (stop - start)
            if stop <= head:
                wire_head += delta
            elif start < head:
                wire_head -= head - start
                head = start
            if start < end:
                if end < stop:
                    wire_end += stop - end
                    end = stop
                wire_end += delta
        excerpt = text[:head] + separator + text[end:]
        expected = protected[:wire_head] + separator + protected[wire_end:]
        return excerpt if self._protect_text(excerpt, field)[0] == expected else None

    def _protect_readback(self, page: dict[str, Any], limit: int) -> dict[str, Any]:
        # Scan the whole authorized page before trimming. Include any intersected
        # marker in full and advance the cursor in source characters.
        protected, originals, spans = self._protect_text(page["content"], "content")
        limit = min(limit, len(page["content"]))
        adjustment = 0
        for start, end in spans:
            if start >= limit:
                break
            limit = max(limit, end)
            position = start + adjustment
            marker = protected[position:position + self.max_marker_length]
            self._originals[marker] = originals[marker]
            adjustment += self.max_marker_length - (end - start)
        end = page["offset"] + limit
        has_more = end < page["totalCharacters"]
        result = self.protect_value({
            **page, "content": "", "hasMore": has_more, "nextOffset": end if has_more else None,
        }, protect_keys=True)
        result[self.protect_text("content")] = protected[:limit + adjustment]
        return result

    def _protect_text(
        self, text: str, field_name: str | None,
    ) -> tuple[str, dict[str, str], tuple[tuple[int, int], ...]]:
        if not text:
            return text, {}, ()
        cache_key = None
        cached = None
        if self._protection_cache is not None:
            if self._protection_cache_key is None:
                self._protection_cache_key = hmac.digest(self._key, b"matoloop:privacy-text-cache:v1", "sha256")
            cache_key = (self._protection_cache_key, text, field_name)
            cached = self._protection_cache.get(cache_key)
        if cached is not None:
            return cached
        try:
            results = _analyze(text)
            results.extend(_phone_results(text, field_name))
            # Keep keyword-based protection for structured fields such as {"password": "value"}.
            if field_name is not None and KeywordDetector().analyze_line(
                filename="message.yaml", line=f'{json.dumps(field_name)}: "value"',
            ):
                results.append(RecognizerResult(entity_type="SECRET", start=0, end=len(text), score=1.0))
        except PseudonymizationError:
            raise
        except Exception as exc:
            raise PseudonymizationError("privacy.pseudonymizationFailed") from exc
        selected = []
        occupied: list[tuple[int, int]] = []
        for result in sorted(
            results,
            key=lambda item: (-item.score, -(item.end - item.start), item.start),
        ):
            if any(result.start < end and result.end > start for start, end in occupied):
                continue
            selected.append(result)
            occupied.append((result.start, result.end))
        protected = text
        detected: dict[str, str] = {}
        for result in sorted(selected, key=lambda item: item.start, reverse=True):
            original = text[result.start : result.end]
            identity = json.dumps((result.entity_type, original), ensure_ascii=False).encode()
            digest = hmac.digest(self._key, identity, "sha256").hex()[:32].upper()
            marker = f"{self.marker_prefix}{digest}]]"
            if detected.get(marker, self._originals.get(marker, original)) != original:
                raise PseudonymizationError("privacy.pseudonymizationFailed")
            detected[marker] = original
            protected = protected[: result.start] + marker + protected[result.end :]
        spans = tuple(sorted(occupied))
        if self._protection_cache is not None and cache_key is not None:
            self._protection_cache.store(cache_key, protected, detected, spans)
        return protected, detected, spans

    def restore_text(
        self,
        text: str,
        *,
        unknown_marker_replacement: str | None = None,
        on_unknown_marker: Callable[[], None] | None = None,
    ) -> str:
        def restore(match: re.Match[str]) -> str:
            marker = match.group()
            if marker in self._originals:
                return self._originals[marker]
            if unknown_marker_replacement is None:
                raise UnresolvedPrivacyPlaceholder(malformed=_TRANSMITTED_MARKER_PATTERN.fullmatch(marker) is None)
            if on_unknown_marker is not None:
                on_unknown_marker()
            return unknown_marker_replacement

        return _MARKER_PATTERN.sub(restore, text)


class StreamingPseudonymRestorer:
    def __init__(
        self,
        pseudonymizer: RequestPseudonymizer,
        *,
        unknown_marker_replacement: str | None = None,
        on_unknown_marker: Callable[[], None] | None = None,
    ) -> None:
        self._pseudonymizer = pseudonymizer
        self._prefix = pseudonymizer.marker_prefix
        self._unknown_marker_replacement = unknown_marker_replacement
        self._on_unknown_marker = on_unknown_marker
        self._buffer = ""

    def feed(self, text: str) -> str:
        self._buffer += text
        restored: list[str] = []
        while self._buffer:
            marker_start = self._buffer.find(self._prefix)
            if marker_start < 0:
                retained = 0
                for length in range(1, min(len(self._buffer), len(self._prefix) - 1) + 1):
                    if self._prefix.startswith(self._buffer[-length:]):
                        retained = length
                safe_end = len(self._buffer) - retained
                restored.append(self._buffer[:safe_end])
                self._buffer = self._buffer[safe_end:]
                break
            if marker_start > 0:
                restored.append(self._buffer[:marker_start])
                self._buffer = self._buffer[marker_start:]
                continue
            marker_end = self._buffer.find("]]", len(self._prefix))
            if marker_end < 0:
                if (
                    self._pseudonymizer.max_marker_length
                    and len(self._buffer) > self._pseudonymizer.max_marker_length
                ):
                    if self._unknown_marker_replacement is None:
                        raise PseudonymizationError("privacy.pseudonymizationFailed")
                    restored.append(self._unknown_marker_replacement)
                    self._buffer = self._buffer[
                        self._pseudonymizer.max_marker_length :
                    ]
                    if self._on_unknown_marker is not None:
                        self._on_unknown_marker()
                    continue
                break
            marker_end += 2
            restored.append(
                self._pseudonymizer.restore_text(
                    self._buffer[:marker_end],
                    unknown_marker_replacement=self._unknown_marker_replacement,
                    on_unknown_marker=self._on_unknown_marker,
                )
            )
            self._buffer = self._buffer[marker_end:]
        return "".join(restored)

    def flush(self) -> str:
        remaining = self._pseudonymizer.restore_text(
            self._buffer,
            unknown_marker_replacement=self._unknown_marker_replacement,
            on_unknown_marker=self._on_unknown_marker,
        )
        self._buffer = ""
        return remaining
