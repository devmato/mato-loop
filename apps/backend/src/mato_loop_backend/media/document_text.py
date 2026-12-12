from collections.abc import Iterator
from io import StringIO

MAX_DOCUMENT_LINE_LENGTH = 2_000


def document_text_lines(text: str) -> Iterator[str]:
    """Use the same CRLF/CR/LF line boundaries as a regular UTF-8 read."""
    with StringIO(text, newline=None) as handle:
        for line in handle:
            yield line.removesuffix("\n")
