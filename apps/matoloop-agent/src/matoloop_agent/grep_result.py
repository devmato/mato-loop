"""Bound the previews returned by both Agent search adapters."""

import json

MAX_GREP_BYTES = 50 * 1024
MAX_MATCH_TEXT = 2_000
GREP_TIMEOUT_SECONDS = 30


def match_preview(text: str, offset: int) -> str:
    start = max(0, min(offset - MAX_MATCH_TEXT // 2, len(text) - MAX_MATCH_TEXT))
    return text[start : start + MAX_MATCH_TEXT]


class GrepResult:
    """Collect bounded rows. Add methods return True when the search must stop."""

    def __init__(self, mode: str, limit: int, context: int, max_bytes: int) -> None:
        self.key = {"content": "matches", "files_with_matches": "paths", "count": "counts"}[mode]
        self.limit = limit
        self.context = context
        self.remaining = min(MAX_GREP_BYTES, max_bytes) - 32
        self.rows: list = []
        self.hits = 0
        self.clipped = False

    def _append(self, row: str | dict) -> bool:
        self.remaining -= len(json.dumps(row, ensure_ascii=False).encode()) + 1
        if self.remaining < 0 or len(self.rows) >= 100:
            return True
        self.rows.append(row)
        return False

    def add_file(self, path: str, count: int) -> bool:
        row = path if self.key == "paths" else {"path": path, "count": count}
        return len(self.rows) >= self.limit or self._append(row)

    def add_line(self, path: str, number: int, text: str, offset: int | None) -> bool:
        row = {"path": path, "line": number, "text": match_preview(text, offset or 0)}
        if offset is None:
            row["context"] = True
        elif self.hits >= self.limit:
            return True
        else:
            self.hits += 1
        self.clipped |= len(text) > MAX_MATCH_TEXT
        return self._append(row)

    def finish(self, truncated: bool = False) -> dict:
        rows = self.rows
        if self.context and (truncated or self.clipped):
            # Never return leading context for a hit that was cut off by a limit.
            nearby = {
                (m["path"], n)
                for m in rows
                if not m.get("context")
                for n in range(m["line"] - self.context, m["line"] + self.context + 1)
            }
            rows = [m for m in rows if (m["path"], m["line"]) in nearby]
        if self.key == "paths":
            rows.sort()
        else:
            rows.sort(key=lambda m: (m["path"], m.get("line", 0)))
        return {self.key: rows, "truncated": truncated or self.clipped}
