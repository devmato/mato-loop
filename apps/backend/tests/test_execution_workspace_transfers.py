import hashlib
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.api.routes import workspace as workspace_route
from mato_loop_backend.api.workspace_service import (
    FileScope,
    _agent_context,
    _agent_request,
    _file_context,
    _FileContext,
    _normalize_agent_path,
)
from mato_loop_backend.execution import execution_agent_connections
from mato_loop_backend.execution.protocol import ResponseMessage
from mato_loop_backend.files.service import FileRoot, RootFileService
from mato_loop_backend.models import ChatSession, ExecutionAgent, UserAccount
from mato_loop_backend.settings import GeneralSettings, InstanceLimits, SettingsStore


def _user():
    return UserAccount(id=uuid4(), username="test", password_hash="hash")


async def test_owner_context_accepts_arbitrary_absolute_agent_paths(monkeypatch) -> None:
    user = _user()
    agent = ExecutionAgent(id=uuid4(), user_id=user.id, alias="Desktop", integrated=True)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = agent
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=GeneralSettings(integratedComputerEnabled=True)))
    wake = AsyncMock(return_value=True)
    monkeypatch.setattr("mato_loop_backend.api.workspace_service.ensure_awake", wake)
    monkeypatch.setattr(
        "mato_loop_backend.api.workspace_service.execution_agent_connections.snapshot",
        lambda _agent_id: frozenset({"filesystem.read"}) if wake.await_count else None,
    )

    context = await _agent_context(db, user, agent.id, instance_limits=InstanceLimits(), current_directory="/home/user")

    assert context.agent_id == agent.id
    assert context.current_directory == "/home/user"
    assert context.agent_operations == {"filesystem.read"}


async def test_owner_request_injects_no_root_or_working_directory(monkeypatch) -> None:
    agent_id = uuid4()
    request = AsyncMock(
        return_value=ResponseMessage.model_validate(
            {"type": "response", "id": uuid4(), "ok": True, "result": {}}
        )
    )
    monkeypatch.setattr(
        "mato_loop_backend.api.workspace_service.execution_agent_connections.request",
        request,
    )
    context = _FileContext(
        agent_id=agent_id,
        agent_operations=frozenset({"filesystem.read"}),
    )

    await _agent_request(context, "filesystem.read", {"path": "/etc/hosts"})

    request.assert_awaited_once_with(
        agent_id, "filesystem.read", {"path": "/etc/hosts"}
    )


async def test_session_filesystem_context_uses_selected_agent(monkeypatch) -> None:
    user = _user()
    agent_id = uuid4()
    session = ChatSession(
        id=uuid4(),
        user_id=user.id,
        title="Test",
        preferred_execution_agent_id=agent_id,
        current_directory="/home/user/project",
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [session, ExecutionAgent(id=agent_id, user_id=user.id)]
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=GeneralSettings()))
    monkeypatch.setattr(execution_agent_connections, "snapshot", lambda key: frozenset() if key == agent_id else None)

    context = await _file_context(
        FileScope.FILESYSTEM,
        session.id,
        user,
        db,
        instance_limits=InstanceLimits(),
    )

    assert (context.agent_id, context.current_directory) == (agent_id, "/home/user/project")


async def test_filesystem_context_rejects_historical_root_identity() -> None:
    with pytest.raises(ApiError) as error:
        await _file_context(
            FileScope.FILESYSTEM,
            None,
            _user(),
            AsyncMock(spec=AsyncSession),
            root_identity=str(uuid4()),
            execution_agent_id=uuid4(),
            instance_limits=InstanceLimits(),
        )
    assert error.value.code == "file.invalidRoot"


def test_agent_path_normalizer_accepts_the_filesystem_root() -> None:
    assert _normalize_agent_path("/") == "/"


async def test_copy_normalizes_managed_source_and_agent_destination_independently(
    monkeypatch,
) -> None:
    agent_id = uuid4()
    source = _FileContext(
        root_files=RootFileService(uuid4()),
        root=FileRoot.SESSION,
    )
    destination = _FileContext(
        agent_id=agent_id,
        agent_operations=frozenset({"filesystem.import", "filesystem.stat"}),
    )
    contexts = iter((source, destination))
    monkeypatch.setattr(
        workspace_route,
        "_file_context",
        AsyncMock(side_effect=lambda *_args, **_kwargs: next(contexts)),
    )
    monkeypatch.setattr(workspace_route, "_clear_context_grants", AsyncMock())
    opened = Mock(return_value=BytesIO(b"content"))
    monkeypatch.setattr(source.root_files, "open_file", opened)
    monkeypatch.setattr(execution_agent_connections, "transfer_url", lambda *_: "https://test/transfer")
    imported = {"path": "/tmp/file.txt", "size": 7, "sha256": hashlib.sha256(b"content").hexdigest()}
    request = AsyncMock(side_effect=[imported, {
        "path": "/tmp/file.txt", "kind": "file", "size": 7, "modifiedAt": 0.0,
    }])
    monkeypatch.setattr(workspace_route, "_agent_request", request)

    result = await workspace_route._copy_or_move_entry(
        workspace_route.CopyMoveEntryRequest(
            path="docs/file.txt",
            destination="/tmp/file.txt",
            destination_scope=FileScope.FILESYSTEM,
            destination_execution_agent_id=agent_id,
        ),
        _user(),
        AsyncMock(spec=AsyncSession),
        SimpleNamespace(),
        move=False,
        scope=FileScope.SESSION,
        session_id=uuid4(),
        current_directory=None,
        execution_agent_id=None,
    )

    assert result["entry"]["path"] == "/tmp/file.txt"
    opened.assert_called_once_with(FileRoot.SESSION, "docs/file.txt")
    _, operation, payload = request.await_args_list[0].args
    assert operation == "filesystem.import"
    assert payload.items() >= {**imported, "overwrite": False}.items()
