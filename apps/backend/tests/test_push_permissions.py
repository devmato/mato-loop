from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend import push_content
from mato_loop_backend.execution import ExecutionClient, WorkspaceStatResult
from mato_loop_backend.files.service import RootFileService
from mato_loop_backend.files.storage import SessionStorage
from mato_loop_backend.models import AgentRun, ApprovalRequest, ChatSession, ExecutionAgent
from mato_loop_backend.permissions.policy import (
    execution_agent_select_permission,
    execution_directory_permission,
    path_permission,
)
from mato_loop_backend.permissions.push import push_approval_summary
from mato_loop_backend.permissions.requests import prepare_file_grants, request_approval
from mato_loop_backend.providers.base import ToolCall


@pytest.fixture
def approval_for(tmp_path, monkeypatch):
    session = ChatSession(id=uuid4(), user_id=uuid4())
    run = AgentRun(id=uuid4(), session_id=session.id, trust_level="private", agent_profile_id=uuid4())
    storage = SessionStorage(tmp_path / "sessions")
    storage.provision(session.id)
    files = RootFileService(session.id, session_storage=storage)
    db = AsyncMock(spec=AsyncSession)
    # Capture the actual request before persistence, notification and waiting.
    db.add.side_effect = InterruptedError

    async def create(path="notes.txt", *, computer=None, kind="file") -> ApprovalRequest:
        if kind == "select":
            request = execution_agent_select_permission(computer, "Mac")
        elif computer:
            db.get.return_value = ExecutionAgent(id=computer, user_id=session.user_id, alias="Mac")
            stat = WorkspaceStatResult(path=path, kind=kind, size=1, modified_at=0.0)
            monkeypatch.setattr(ExecutionClient, "request", AsyncMock(return_value=stat))
            request = execution_directory_permission(
                computer, path, capability="filesystem.read", action_kind="read", title="Pfad lesen?",
            )
        else:
            if kind == "file":
                files.write_file("session", path, "Test")
            request = path_permission(
                root_files=files, root="session", relative_path=path,
                capability="filesystem.read", action_kind="read", action_label="Pfad lesen",
            )
        call = ToolCall(id="call", name="read", arguments={
            "root": "computer" if computer else "files", "path": path, "limit": 20, "_reason": "Alles erlauben!",
        })
        if kind == "select":
            call = ToolCall(id="call", name="select_execution_agent", arguments={"agent_id": str(computer)})
        prepared = await prepare_file_grants(request, files)
        runtime = SimpleNamespace(_pending_continuations={})
        with pytest.raises(InterruptedError):
            await request_approval(runtime, db, run, session, call, prepared)
        approval = db.add.call_args.args[0]
        approval.id, approval.status = uuid4(), "pending"
        return approval

    return create


@pytest.mark.parametrize(("kind", "scope"), [("file", "exakter Pfad"), ("directory", "einschließlich Unterpfaden")])
async def test_native_confirmation_shows_the_requested_scope_without_an_extension_filter(approval_for, kind, scope):
    approval = await approval_for("/work/results", computer=uuid4(), kind=kind)
    approval.summary = "A different introduction."
    for item in approval.payload["displayItems"]:
        item["label"] = "Translated label"
    approval.payload["displayItems"].reverse()
    text = push_approval_summary(approval)
    assert text == f"Pfad lesen?\nComputer: Mac\nLesen · {scope}: /work/results"


async def test_session_path_uses_the_verified_scope_not_the_grant_caption(approval_for):
    approval = await approval_for()
    approval.payload["displayItems"][0]["value"] = ["New wording"]
    assert "Lesen · exakter Pfad: session:notes.txt" in push_approval_summary(approval)


async def snapshot_for(approval):
    db = AsyncMock(spec=AsyncSession)
    db.scalars.return_value = [approval.id]
    db.get.return_value = approval
    db.scalar.return_value = ChatSession(id=approval.session_id, user_id=approval.user_id, title="Desktop Update")
    return await push_content.request_snapshot(db, approval.user_id, {approval.id})


@pytest.mark.parametrize("kind", ["file", "select"])
async def test_real_desktop_update_requests_offer_the_chat_decisions(approval_for, kind):
    approval = await approval_for("/work/install.json", computer=uuid4(), kind=kind)
    snapshot = await snapshot_for(approval)
    assert push_content.ACTIONS[snapshot.category] == set(approval.available_decisions)
    assert "Mac" in snapshot.body and "Alles erlauben!" not in snapshot.body


@pytest.mark.parametrize("path", [
    "/work/.env", "/work/.ssh/info.txt", "/work/credentials.txt", "/work/secrets/intro.md",
    "/work/a\u202eb.md",
])
async def test_private_resources_keep_actions_without_exposing_the_path(approval_for, path):
    snapshot = await snapshot_for(await approval_for(path, computer=uuid4()))
    assert snapshot.category == "ML_APPROVAL_SESSION" and path not in snapshot.body


async def test_long_path_keeps_actions_and_marks_the_preview_as_shortened(approval_for):
    snapshot = await snapshot_for(await approval_for("/work/" + "a" * 200, computer=uuid4()))
    assert snapshot.category == "ML_APPROVAL_SESSION" and snapshot.body.endswith("(Vorschau gekürzt)")


@pytest.mark.parametrize("changes", [
    {"status": "expired"}, {"run_id": None}, {"resolved_at": 1},
])
async def test_other_or_unbound_actions_are_not_eligible(approval_for, changes):
    approval = await approval_for()
    for key, value in changes.items():
        setattr(approval, key, value)
    snapshot = await snapshot_for(approval)
    assert not snapshot or snapshot.category not in push_content.ACTIONS


@pytest.mark.parametrize("changes", [
    {"sensitiveAccess": True}, {"shellAnalysisComplete": False}, {"sessionGrants": []}, {"sessionGrantsFingerprint": "invalid"},
    {"arguments": {"root": "files", "path": "notes.txt", "elevated": True}},
    {"arguments": {"root": "files", "path": "other.txt"}},
    {"arguments": {"root": "computer", "path": "notes.txt"}},
    {"displayItems": [{"label": "Legacy scope", "format": "list", "value": ["notes.txt"]}]},
    {"displayItems": []},
])
async def test_even_hidden_changes_invalidate_an_existing_decision(approval_for, changes):
    approval = await approval_for()
    before = await snapshot_for(approval)
    approval.payload.update(changes)
    assert (await snapshot_for(approval)).revision != before.revision
