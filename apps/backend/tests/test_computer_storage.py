from unittest.mock import AsyncMock

import pytest

from mato_loop_backend.execution.client import (
    ExecutionClientError,
    WorkspaceListResult,
    WorkspaceWriteResult,
)
from mato_loop_backend.files.computer import ComputerStorage


@pytest.mark.parametrize("path", ["/other/report", "/work/nested/report", "/work/different"])
async def test_list_rejects_entries_not_matching_the_requested_child(path: str) -> None:
    reply = WorkspaceListResult(
        entries=[{"name": "report", "path": path, "kind": "file", "size": 1, "modifiedAt": 0.0}],
        has_more=False,
    )
    storage = ComputerStorage(AsyncMock(request=AsyncMock(return_value=reply)))
    with pytest.raises(ExecutionClientError, match=r"^executionAgent\.protocolError$"):
        await storage.list("/work")


async def test_conditional_write_rejects_digest_for_different_content() -> None:
    reply = WorkspaceWriteResult(path="/work/report", size=3, sha256="b" * 64)
    storage = ComputerStorage(AsyncMock(request=AsyncMock(return_value=reply)))
    with pytest.raises(ExecutionClientError, match=r"^executionAgent\.protocolError$"):
        await storage.write("/work/report", b"new", expected="a" * 64)
