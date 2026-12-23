"""Runtime coding regression with scripted provider and execution transport responses.

This checks orchestration, not filesystem behavior, executable modes, process execution,
or WebSocket transport. Standalone primitive tests cover those independently.
"""

import json
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from runtime_helpers import (
    _assert_wire_append,
    _assistant_messages,
    _enable_runtime_wire_context,
    _runtime_setup,
    _tool_messages,
    scripted_provider,
)

import mato_loop_backend.agent.loop as mock_agent_loop
import mato_loop_backend.agent.runtime as mock_agent_runtime
from mato_loop_backend.agent.runtime import AgentRuntime
from mato_loop_backend.execution.protocol import EventMessage, ResponseMessage
from mato_loop_backend.files.service import RootFileService, SessionStorage
from mato_loop_backend.models import WebSearchPolicy
from mato_loop_backend.permissions.policy import PermissionDecision, PermissionPolicy
from mato_loop_backend.providers.base import ProviderResult, ToolCall
from mato_loop_backend.providers.openai_compatible import _chat_body
from mato_loop_backend.tools.catalog import tool_registry


@pytest.mark.parametrize("patch_error", ["file.patchContextMismatch", "tool.invalidArguments"])
async def test_native_coding_replays_patch_repairs_checks_and_diff(tmp_path, monkeypatch, skill_library, patch_error):
    agent_id = uuid4()
    directory = "/home/test/project"
    revision = "a" * 64
    operations = (
        "filesystem.stat", "filesystem.read", "filesystem.patch", "shell.inspect", "shell.run", "shell.run.chat",
    )
    execute_definition = tool_registry._execute_definition
    db, run, _, _, events = await _runtime_setup(
        monkeypatch, [],
        search_policy=WebSearchPolicy.AVAILABLE,
        execution_agent_id=agent_id,
        execution_operations=operations,
        user_content="Fix check.sh, preserve my changes, run it and review git diff.",
    )
    await _enable_runtime_wire_context(monkeypatch, db, run, "chat_completions")
    run.current_directory_snapshot = directory
    db.get.return_value.current_directory = directory
    monkeypatch.setattr(tool_registry, "_execute_definition", execute_definition)
    monkeypatch.setattr(
        PermissionPolicy, "evaluate", AsyncMock(return_value=PermissionDecision.ALLOW),
    )
    storage = SessionStorage(tmp_path / "sessions")
    storage.provision(run.session_id)
    def _mock_value(session_id, **kwargs):
        return RootFileService(session_id, session_storage=storage, **kwargs)
    for _mock_target in (mock_agent_runtime, mock_agent_loop,):
        monkeypatch.setattr(_mock_target, 'RootFileService', _mock_value)

    patch = '''*** Begin Patch
*** Update File: check.sh
@@
-test "old" = "fixed"
+test "fixed" = "fixed"
*** End Patch
'''
    diff = '+# existing user change\n-test "old" = "fixed"\n+test "fixed" = "fixed"\n'
    calls = [
        ToolCall("read", "read", {
            "root": "workspace", "path": "check.sh",
            "_reason": "Read the file before editing it.",
        }),
        ToolCall("failing-check", "shell_run", {
            "command": "./check.sh",
            "_reason": "Run the existing check before changing the file.",
        }),
        ToolCall("bad-context", "apply_patch", {
            "patchText": patch.replace('test "old"', 'test "missing"'),
            "_reason": "Apply the focused fix.",
        }),
        ToolCall("patch", "apply_patch", {
            "patchText": patch,
            "_reason": "Apply the fix to the exact source text.",
        }),
        ToolCall("check", "shell_run", {
            "command": "./check.sh",
            "_reason": "Verify that the corrected check passes.",
        }),
        ToolCall("diff", "shell_run", {
            "command": "git diff -- check.sh",
            "_reason": "Review the final changes for unintended edits.",
        }),
    ]
    dispatched = []
    step = 0

    async def request(selected_agent_id, operation, arguments, *, on_event=None, **_kwargs):
        assert selected_agent_id == agent_id
        dispatched.append((operation, arguments))
        request_id = uuid4()
        if operation == "filesystem.stat":
            result = {"path": directory + "/check.sh", "kind": "file", "size": 70, "modifiedAt": 0.0}
        elif operation == "filesystem.read":
            result = {
                "content": '1: #!/bin/sh\n2: # existing user change\n3: test "old" = "fixed"',
                "linesRead": 3, "hasMore": False, "truncatedLines": [], "sha256": revision,
            }
        elif operation == "filesystem.patch":
            assert arguments == {"patch": calls[step - 1].arguments["patchText"].replace("check.sh", directory + "/check.sh")}
            if step == 3:
                return ResponseMessage(
                    type="response", id=request_id, ok=False, error={
                        "code": "request.invalid" if patch_error == "tool.invalidArguments" else patch_error,
                        **({"params": {"field": "patchText", "reason": "invalid_value"}}
                           if patch_error == "tool.invalidArguments" else {}),
                    },
                )
            result = {"files": [{
                "operation": "update", "path": directory + "/check.sh", "sha256": "b" * 64, "size": 72,
            }]}
        elif operation == "shell.inspect":
            assert arguments["currentDirectory"] == directory
            result = {
                "targets": [], "analysisComplete": False, "classification": "write",
                "readOnly": False, "requiredCategories": ["write"], "commands": [], "inspectionRevision": "c" * 64,
            }
        else:
            assert operation == "shell.run.chat"
            assert arguments["currentDirectory"] == directory
            assert arguments["expectedInspectionRevision"] == "c" * 64
            output = diff if step == 6 else ""
            if output:
                await on_event(EventMessage(type="event", id=request_id, event="stdout", data=output))
            result = {
                "exitCode": 1 if step == 2 else 0, "timedOut": False, "durationMs": 1,
                "stdoutBytes": len(output), "stderrBytes": 0,
                "stdoutTruncated": False, "stderrTruncated": False,
            }
        return ResponseMessage(type="response", id=request_id, ok=True, result=result)

    monkeypatch.setattr(
        "mato_loop_backend.execution.client.execution_agent_connections.request", request,
    )
    final = "The corrected check passes; the diff includes your comment."
    last_body = None

    async def complete(_db, **kwargs):
        nonlocal step, last_body
        messages = _tool_messages(db)
        assert len(messages) == step
        body = _chat_body(kwargs["prepared_request"].request_for_transport())
        if step:
            _, appended = _assert_wire_append(last_body, body, "messages")
            result, = [message for message in appended if message["role"] == "tool"]
            assert result["tool_call_id"] == messages[-1].tool_call_id == calls[step - 1].id
            sent = json.loads(result["content"])
            assert sent.pop("hostSelectedComputer")["executionAgentId"] == str(agent_id)
            previous = json.loads(messages[-1].content) if step > 1 else None
            if step == 1:
                assert sent == {"result": messages[-1].content}
                assert "# existing user change" in messages[-1].content
                read_event = next(event for event in events if event.get("type") == "tool.completed")
                assert read_event["metadata"]["sha256"] == revision
            elif step in {2, 5, 6}:
                # The model receives the full output, not duplicate execution arguments.
                assert sent["output"] == previous["output"]
                assert sent.get("error") == previous.get("error")
                assert sent["exitCode"] == previous["exitCode"] and sent["timedOut"] is False
                assert "requestedArguments" not in sent and "executedArguments" not in sent
                assert previous["exitCode"] == (1 if step == 2 else 0)
                assert previous["timedOut"] is False
                assert messages[-1].provider_data["_matoloop"].get("errorCode") == (
                    "process.commandFailed" if step == 2 else None
                )
            elif step == 3:
                assert sent == previous
                assert previous["error"]["code"] == patch_error
            elif step == 4:
                assert sent == {"files": [{"operation": "update", "path": "check.sh"}], "relativeTo": directory}
                assert "error" not in previous
            if step == 6:
                assert previous["output"]["stdout"] == diff
                return ProviderResult(content=final, finish_reason="stop")
        last_body = body
        call = calls[step]
        assert call.name in {schema["name"] for schema in kwargs["tools"]}
        step += 1
        return ProviderResult(tool_calls=[call], finish_reason="tool_calls")

    scripted_provider(monkeypatch, complete)
    await AgentRuntime._execute_loop(db, run)

    assert step == len(calls)
    assert _tool_messages(db)[2].provider_data["_matoloop"]["toolRepair"] == "recovered"
    assert _assistant_messages(db)[-1].content == final
    assert any(
        event.get("type") == "message.completed" and event["message"]["content"] == final
        for event in events
    )
    assert [operation for operation, _ in dispatched] == [
        "filesystem.stat", "filesystem.read", "shell.inspect", "shell.run.chat",
        "filesystem.patch", "filesystem.patch", "shell.inspect", "shell.run.chat",
        "shell.inspect", "shell.run.chat",
    ]
    stored = next(call for row in _assistant_messages(db) for call in row.tool_calls or [] if call["id"] == "patch")
    assert stored["arguments"]["patchText"] == patch
