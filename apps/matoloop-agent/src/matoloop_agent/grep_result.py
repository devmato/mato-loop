"""Bound the previews returned by both Agent search adapters."""

MAX_GREP_BYTES = 50 * 1024
MAX_MATCH_TEXT = 2_000
GREP_TIMEOUT_SECONDS = 30


def match_preview(text: str, offset: int) -> str:
    start = max(0, min(offset - MAX_MATCH_TEXT // 2, len(text) - MAX_MATCH_TEXT))
    return text[start : start + MAX_MATCH_TEXT]
