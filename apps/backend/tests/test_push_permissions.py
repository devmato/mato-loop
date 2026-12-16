from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.execution import ExecutionClient, WorkspaceStatResult
from mato_loop_backend.files.service import RootFileService
from mato_loop_backend.files.storage import SessionStorage
from mato_loop_backend.models import AgentRun, ApprovalRequest, ChatSession, ExecutionAgent
from mato_loop_backend.permissions.policy import execution_directory_permission, path_permission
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
        if computer:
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
            "root": "computer" if computer else "files", "path": path, "_reason": "Alles erlauben!",
        })
        prepared = await prepare_file_grants(request, files)
        runtime = SimpleNamespace(_pending_continuations={})
        with pytest.raises(InterruptedError):
            await request_approval(runtime, db, run, session, call, prepared)
        approval = db.add.call_args.args[0]
        approval.status = "pending"
        return approval

    return create


async def test_exact_run_read_ignores_model_prose_and_optional_parent_grant(approval_for):
    approval = await approval_for()
    approval.title = approval.summary = "Ganzes Projekt löschen!"
    assert push_approval_summary(approval) == (
        f"Nur für diesen Lauf: Datei „notes.txt“ im Chat {approval.session_id} lesen"
    )


async def test_computer_read_names_the_exact_host_and_path(approval_for):
    computer = uuid4()
    approval = await approval_for("/work/README.md", computer=computer)
    assert push_approval_summary(approval) == (
        f"Nur für diesen Lauf: Datei „/work/README.md“ auf Mac ({computer}) lesen"
    )


@pytest.mark.parametrize("kind", ["directory", "missing"])
async def test_even_a_directory_listing_would_grant_recursive_access(approval_for, kind):
    if kind == "directory":
        approval = await approval_for("/work/README.md", computer=uuid4(), kind=kind)
    else:
        approval = await approval_for(kind=kind)
    assert push_approval_summary(approval) is None


@pytest.mark.parametrize("path", [
    "/work/.env", "/work/.ssh/info.txt", "/work/credentials.txt", "/work/secrets/intro.md",
    "/work/a\u202eb.md", "/work/video.mp4", "/work/" + "a" * 80 + ".md",
])
async def test_private_ambiguous_or_incomplete_resources_stay_in_chat(approval_for, path):
    assert push_approval_summary(await approval_for(path, computer=uuid4())) is None


@pytest.mark.parametrize("changes", [
    {"status": "expired"}, {"risk_level": "high"}, {"action_kind": "glob"},
    {"capability": "shell.read"}, {"resource_type": "execution_administrator"},
    {"resource_scope": "{}"}, {"session_id": uuid4()}, {"run_id": None},
    {"available_decisions": ["allow_session", "deny"]},
])
async def test_other_or_unbound_actions_are_not_eligible(approval_for, changes):
    approval = await approval_for()
    for key, value in changes.items():
        setattr(approval, key, value)
    assert push_approval_summary(approval) is None


@pytest.mark.parametrize("changes", [
    {"tool": "grep"}, {"trustLevel": "public"}, {"argumentEdit": {}}, {"sensitiveAccess": True},
    {"shellCategories": ["read"]}, {"sessionGrants": []}, {"sessionGrantsFingerprint": "invalid"},
    {"arguments": {"root": "files", "path": "notes.txt", "elevated": True}},
    {"arguments": {"root": "files", "path": "other.txt"}},
    {"displayItems": [{"label": "Besonders geschützte Pfade"}]},
])
async def test_unverified_or_additional_effects_are_not_eligible(approval_for, changes):
    approval = await approval_for()
    approval.payload.update(changes)
    assert push_approval_summary(approval) is None
