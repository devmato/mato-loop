import asyncio
import threading
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.api.routes import users as user_routes
from mato_loop_backend.models import ChatSession, Project, SettingRecord, UserAccount
from mato_loop_backend.settings import SettingsStore, UserPreferences


def _user(*, admin: bool = False, active: bool = True, password_hash: str | None = "hash"):
    return UserAccount(
        id=uuid4(),
        username=f"user-{uuid4().hex}",
        password_hash=password_hash,
        is_admin=admin,
        is_active=active,
    )


def test_update_requires_an_actual_value() -> None:
    with pytest.raises(ValidationError):
        user_routes.UserUpdateRequest()
    with pytest.raises(ValidationError):
        user_routes.UserUpdateRequest(is_admin=None)


async def test_language_preference_is_owner_bound_and_preserves_other_preferences(monkeypatch):
    user = _user()
    settings = UserPreferences(dark_mode=True, session_tabs_enabled=True)
    load = AsyncMock(return_value=settings)
    save = AsyncMock()
    monkeypatch.setattr(SettingsStore, "load", load)
    monkeypatch.setattr(SettingsStore, "save", save)
    db = AsyncMock(spec=AsyncSession)
    result = await user_routes.update_user_preferences(user_routes.UserPreferencesRequest(preferredLanguage="de-DE"), user, db)
    assert (result, settings.dark_mode, load.await_args.kwargs, save.await_args.kwargs) == (
        {"preferredLanguage": "de-DE", "messageSize": "standard", "composerStatusEnabled": False, "chatEventsEnabled": True, "sessionsPosition": "belowProjects",
         "inAppNotificationsEnabled": False, "inAppNotificationsMobile": False,
         "inAppNotificationSeconds": 30, "inAppRequestsPersistent": True,
         "sessionsPageSize": 8, "sessionTabsEnabled": True,
         "sessionTabsPosition": "bottom", "sessionTabsOrder": "project",
         "sessionTabsLimit": 10, "trashEnabled": False, "trashRetentionDays": 30, "shellAutoBackground": True,
         "shellBackgroundAfterSeconds": 120}, True,
        {"user_id": user.id, "for_update": True}, {"user_id": user.id},
    )


@pytest.mark.parametrize("position", ["aboveProjects", "belowProjects"])
async def test_sessions_position_round_trip_preserves_language(monkeypatch, position):
    settings = UserPreferences(preferred_language="de-DE")
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=settings))
    monkeypatch.setattr(SettingsStore, "save", AsyncMock())
    user, db = _user(), AsyncMock(spec=AsyncSession)
    await user_routes.update_user_preferences(
        user_routes.UserPreferencesRequest(sessionsPosition=position), user, db,
    )
    assert await user_routes.get_user_preferences(user, db) == {
        "preferredLanguage": "de-DE", "messageSize": "standard", "sessionsPosition": position,
        "composerStatusEnabled": False,
        "chatEventsEnabled": True,
        "inAppNotificationsEnabled": False,
        "inAppNotificationsMobile": False,
        "inAppNotificationSeconds": 30,
        "inAppRequestsPersistent": True,
        "sessionsPageSize": 8,
        "sessionTabsEnabled": False,
        "sessionTabsPosition": "bottom",
        "sessionTabsOrder": "project",
        "sessionTabsLimit": 10,
        "trashEnabled": False, "trashRetentionDays": 30,
        "shellAutoBackground": True, "shellBackgroundAfterSeconds": 120,
    }


@pytest.mark.parametrize("enabled,position,limit,order", [(True, "top", 8, "added"), (False, "bottom", 10, "project")])
async def test_session_tabs_preference_round_trip(monkeypatch, enabled, position, limit, order):
    settings = UserPreferences(session_tabs_enabled=not enabled, session_tabs_limit=3)
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=settings))
    monkeypatch.setattr(SettingsStore, "save", AsyncMock())
    user, db = _user(), AsyncMock(spec=AsyncSession)
    updated = await user_routes.update_user_preferences(
        user_routes.UserPreferencesRequest(sessionTabsEnabled=enabled, sessionTabsPosition=position, sessionTabsLimit=limit,
                                          sessionTabsOrder=order, composerStatusEnabled=enabled, chatEventsEnabled=enabled,
                                          inAppNotificationsEnabled=enabled), user, db,
    )
    loaded = await user_routes.get_user_preferences(user, db)
    assert (updated["sessionTabsEnabled"], loaded["sessionTabsEnabled"], loaded["sessionTabsPosition"]) == (enabled, enabled, position)
    assert updated["sessionTabsLimit"] == loaded["sessionTabsLimit"] == limit
    assert updated["sessionTabsOrder"] == loaded["sessionTabsOrder"] == order
    assert updated["composerStatusEnabled"] == loaded["composerStatusEnabled"] == enabled
    assert updated["chatEventsEnabled"] == loaded["chatEventsEnabled"] == enabled
    assert updated["inAppNotificationsEnabled"] == loaded["inAppNotificationsEnabled"] == enabled
    assert loaded["inAppNotificationsMobile"] is False


@pytest.mark.parametrize("saved,expected", [(None, 10), (100, 20)])
def test_legacy_tab_limit_loads_within_current_bounds(saved, expected):
    assert UserPreferences.model_validate({"session_tabs_limit": saved}).session_tabs_limit == expected


@pytest.mark.parametrize("value", [None, 0, 21, 1.5, True, "8"])
def test_session_tabs_limit_rejects_invalid_values(value):
    with pytest.raises(ValidationError):
        user_routes.UserPreferencesRequest(sessionTabsLimit=value)


async def test_sessions_page_size_round_trip(monkeypatch):
    settings = UserPreferences()
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=settings))
    monkeypatch.setattr(SettingsStore, "save", AsyncMock())
    user, db = _user(), AsyncMock(spec=AsyncSession)
    await user_routes.update_user_preferences(
        user_routes.UserPreferencesRequest(sessionsPageSize=35), user, db,
    )
    assert (await user_routes.get_user_preferences(user, db))["sessionsPageSize"] == 35


@pytest.mark.parametrize("value", [0, 101, 1.5, True, "10"])
def test_sessions_page_size_rejects_invalid_values(value):
    with pytest.raises(ValidationError):
        user_routes.UserPreferencesRequest(sessionsPageSize=value)


def test_message_size_preference_rejects_unknown_values():
    with pytest.raises(ValidationError):
        user_routes.UserPreferencesRequest(messageSize="compact")


@pytest.mark.parametrize("fields", [
    {"inAppNotificationsMobile": "true"},
    {"inAppNotificationSeconds": 15}, {"inAppNotificationSeconds": False},
    {"inAppNotificationSeconds": "30"}, {"inAppRequestsPersistent": 1},
])
def test_in_app_preferences_reject_invalid_values(fields):
    with pytest.raises(ValidationError):
        user_routes.UserPreferencesRequest(**fields)


async def test_partial_preference_updates_preserve_display_settings():
    user, db = _user(), AsyncMock(spec=AsyncSession)
    db.scalar.return_value = SettingRecord(key=UserPreferences.settings_key, user_id=user.id, data={})
    await user_routes.update_user_preferences(
        user_routes.UserPreferencesRequest(
            messageSize="small", inAppNotificationsEnabled=True, inAppNotificationsMobile=True,
            inAppNotificationSeconds=0, inAppRequestsPersistent=False,
        ),
        user, db,
    )
    await user_routes.update_user_preferences(
        user_routes.UserPreferencesRequest(shellAutoBackground=False, shellBackgroundAfterSeconds=45), user, db,
    )
    settings = await user_routes.get_user_preferences(user, db)
    assert settings["inAppNotificationsMobile"] is True
    assert (settings["inAppNotificationSeconds"], settings["inAppRequestsPersistent"]) == (0, False)
    assert (settings["messageSize"], settings["shellAutoBackground"], settings["shellBackgroundAfterSeconds"]) == (
        "small", False, 45,
    )


async def test_workspace_state_persists_order_preview_and_partial_fields():
    user, db = _user(), AsyncMock(spec=AsyncSession)
    project_id = uuid4()
    session = ChatSession(id=uuid4(), user_id=user.id, project_id=project_id, title="Current title")
    record = SettingRecord(key=UserPreferences.settings_key, user_id=user.id, data={"dark_mode": True})
    db.scalar.return_value = record
    db.scalars.return_value = MagicMock(all=MagicMock(return_value=[session]))
    tabs = [
        {"sessionId": None, "projectId": None, "title": "New draft", "preview": False, "addedAt": 0, "lastUsedAt": 0},
        {"sessionId": str(session.id), "projectId": None, "title": "Stale title", "preview": True, "addedAt": 100, "lastUsedAt": 123},
    ]
    await user_routes.update_workspace_state(user_routes.WorkspaceStateRequest(sessionTabs=tabs), user, db)
    updated = await user_routes.update_workspace_state(user_routes.WorkspaceStateRequest(controlCenterOpen=True), user, db)
    session.title = "Renamed elsewhere"
    loaded = await user_routes.get_workspace_state(user, db)
    assert (updated, loaded, record.data["dark_mode"], record.data["control_center_open"]) == (
        {"sessionTabs": [tabs[0], {**tabs[1], "projectId": str(project_id), "title": "Current title"}], "controlCenterOpen": True},
        {"sessionTabs": [tabs[0], {**tabs[1], "projectId": str(project_id), "title": "Renamed elsewhere"}], "controlCenterOpen": True},
        True, True,
    )
    await user_routes.update_workspace_state(user_routes.WorkspaceStateRequest(sessionTabs=[]), user, db)
    assert record.data["session_tabs"] == [] and record.data["control_center_open"] is True


async def test_workspace_usage_only_updates_saved_tabs_and_preserves_recency():
    user, db = _user(), AsyncMock(spec=AsyncSession)
    session = ChatSession(id=uuid4(), user_id=user.id, title="Open tab")
    record = SettingRecord(key=UserPreferences.settings_key, user_id=user.id, data={})
    db.scalar.return_value = record
    db.scalars.return_value = MagicMock(all=MagicMock(return_value=[session]))
    saved = {"sessionId": str(session.id), "projectId": None, "title": session.title, "preview": False, "addedAt": 5, "lastUsedAt": 10}
    await user_routes.update_workspace_state(user_routes.WorkspaceStateRequest(sessionTabs=[saved]), user, db)
    updated = await user_routes.update_workspace_state(user_routes.WorkspaceStateRequest(sessionTabUsage=[
        {"sessionId": session.id, "lastUsedAt": 20}, {"sessionId": uuid4(), "lastUsedAt": 30},
    ]), user, db)
    stale = await user_routes.update_workspace_state(user_routes.WorkspaceStateRequest(sessionTabs=[saved]), user, db)
    assert updated["sessionTabs"] == stale["sessionTabs"] == [{**saved, "lastUsedAt": 20}]


async def test_workspace_state_defaults(monkeypatch):
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=UserPreferences()))
    assert await user_routes.get_workspace_state(_user(), AsyncMock(spec=AsyncSession)) == {
        "sessionTabs": [], "controlCenterOpen": False,
    }


@pytest.mark.parametrize("reference", ["sessionId", "projectId"])
async def test_workspace_state_prunes_invalid_references_and_filters_stale_tabs(monkeypatch, reference):
    user, db = _user(), AsyncMock(spec=AsyncSession)
    tab = {reference: str(uuid4())}
    settings = UserPreferences(session_tabs=[tab])
    load, save = AsyncMock(return_value=settings), AsyncMock()
    monkeypatch.setattr(SettingsStore, "load", load)
    monkeypatch.setattr(SettingsStore, "save", save)
    db.scalars.return_value = MagicMock(all=MagicMock(return_value=[]))
    assert await user_routes.get_workspace_state(user, db) == {"sessionTabs": [], "controlCenterOpen": False}
    result = await user_routes.update_workspace_state(user_routes.WorkspaceStateRequest(sessionTabs=[tab, {}]), user, db)
    assert result["sessionTabs"] == [{"sessionId": None, "projectId": None, "title": "", "preview": False, "addedAt": 0, "lastUsedAt": 0}]
    save.assert_awaited_once_with(db, settings, user_id=user.id)
    load.assert_awaited_with(db, UserPreferences, user_id=user.id, for_update=True)
    sql = str(db.scalars.await_args.args[0].compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert str(user.id) in sql and "user_id =" in sql
    if reference == "sessionId":
        assert "parent_session_id IS NULL" in sql and "NOT IN" in sql
        assert "chat_sessions.delete_at IS NOT NULL" in sql and "projects.delete_at IS NOT NULL" in sql
    else:
        assert "projects.archived_at IS NULL" in sql and "projects.delete_at IS NULL" in sql
    assert await user_routes.get_workspace_state(user, db) == result


async def test_workspace_state_canonicalizes_mismatched_session_project(monkeypatch):
    user, db = _user(), AsyncMock(spec=AsyncSession)
    session = ChatSession(id=uuid4(), user_id=user.id, project_id=None, title="Owned")
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=UserPreferences()))
    monkeypatch.setattr(SettingsStore, "save", AsyncMock())
    db.scalars.return_value = MagicMock(all=MagicMock(return_value=[session]))
    result = await user_routes.update_workspace_state(user_routes.WorkspaceStateRequest(sessionTabs=[
        {"sessionId": session.id, "projectId": uuid4()},
    ]), user, db)
    assert result["sessionTabs"] == [
        {"sessionId": str(session.id), "projectId": None, "title": "Owned", "preview": False, "addedAt": 0, "lastUsedAt": 0},
    ]


@pytest.mark.parametrize("tabs", [
    [{}, {}],
    [{"projectId": "00000000-0000-4000-8000-000000000001"}] * 2,
    [{"sessionId": "00000000-0000-4000-8000-000000000001"}] * 2,
    [{"preview": True}, {"sessionId": "00000000-0000-4000-8000-000000000001", "preview": True}],
    [{"sessionId": str(uuid4())} for _ in range(101)],
    [{"title": "x" * 241}],
    [{"preview": "true"}],
    [{"content": "Draft text must not be stored"}],
    [{"attachments": []}],
    None,
])
def test_workspace_tabs_reject_invalid_payloads(tabs):
    with pytest.raises(ValidationError):
        user_routes.WorkspaceStateRequest(sessionTabs=tabs)
    with pytest.raises(ValidationError):
        UserPreferences(session_tabs=tabs)


@pytest.mark.parametrize("value", [None, "false", 1])
def test_workspace_control_center_requires_boolean(value):
    with pytest.raises(ValidationError):
        user_routes.WorkspaceStateRequest(controlCenterOpen=value)


def test_sessions_position_rejects_unknown_values():
    with pytest.raises(ValidationError):
        user_routes.UserPreferencesRequest(sessionsPosition="top")


@pytest.mark.parametrize("value", ["", "de_DE", "de\r\nX: 1", "x" * 36])
def test_language_preference_rejects_invalid_tags(value):
    with pytest.raises(ValidationError):
        user_routes.UserPreferencesRequest(preferredLanguage=value)


async def test_create_user_maps_duplicate_username(monkeypatch) -> None:
    db = AsyncMock(spec=AsyncSession)
    db.commit.side_effect = IntegrityError("insert", {}, Exception("duplicate"))
    monkeypatch.setattr(user_routes, "hash_password", lambda _password: "hashed")

    with pytest.raises(ApiError) as exc_info:
        await user_routes.create_user(
            user_routes.UserCreateRequest(username="test", password="long-password"),
            _user(admin=True),
            db,
        )

    assert exc_info.value.code == "user.usernameExists"
    assert exc_info.value.field == "username"
    db.rollback.assert_awaited_once()


async def test_update_refuses_removing_last_active_admin() -> None:
    admin = _user(admin=True)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [admin, 0]

    with pytest.raises(ApiError) as exc_info:
        await user_routes.update_user(
            admin.id, user_routes.UserUpdateRequest(is_admin=False), admin, db
        )

    assert exc_info.value.code == "user.lastAdmin"
    assert admin.is_admin
    db.commit.assert_not_awaited()


async def test_update_refuses_removing_last_local_admin() -> None:
    target = _user(admin=True)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [target, 1, 0]

    with pytest.raises(ApiError) as exc_info:
        await user_routes.update_user(
            target.id, user_routes.UserUpdateRequest(is_admin=False), _user(admin=True), db
        )

    assert exc_info.value.code == "user.lastLocalAdmin"


async def test_update_deactivates_user_and_revokes_sessions(monkeypatch) -> None:
    admin = _user(admin=True)
    target = _user(admin=True)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.side_effect = [target, 1, 1]
    revoke = AsyncMock()
    quiesce = AsyncMock()
    monkeypatch.setattr(user_routes, "revoke_login_sessions", revoke)
    monkeypatch.setattr(user_routes, "_shielded_quiesce", quiesce)

    result = await user_routes.update_user(
        target.id, user_routes.UserUpdateRequest(is_active=False), admin, db
    )

    assert result["isActive"] is False
    revoke.assert_awaited_once_with(db, target.id)
    quiesce.assert_awaited_once_with(db, target.id)
    db.commit.assert_awaited_once()


async def test_update_refuses_self_deactivation() -> None:
    admin = _user(admin=True)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = admin

    with pytest.raises(ApiError) as exc_info:
        await user_routes.update_user(
            admin.id, user_routes.UserUpdateRequest(is_active=False), admin, db
        )

    assert exc_info.value.code == "user.cannotDeactivateSelf"


async def test_quiesce_cancels_agent_and_dream_runs(monkeypatch) -> None:
    user_id = uuid4()
    run_id = uuid4()
    db = AsyncMock(spec=AsyncSession)
    result = MagicMock()
    result.all.return_value = [run_id]
    db.scalars.return_value = result
    coding_result = MagicMock()
    coding_result.all.return_value = []
    db.execute.side_effect = [MagicMock(), MagicMock(), coding_result, MagicMock()]
    cancel = AsyncMock(return_value=True)
    stop_shells = AsyncMock(return_value=True)
    cancel_titles = AsyncMock(return_value=True)
    wait = AsyncMock()
    monkeypatch.setattr(user_routes.AgentRuntime, "cancel_and_wait", cancel)
    monkeypatch.setattr(user_routes.shell_jobs, "stop_scope", stop_shells)
    monkeypatch.setattr(
        user_routes.AgentRuntime,
        "cancel_and_wait_user_title_tasks",
        cancel_titles,
    )
    monkeypatch.setattr(user_routes.DreamingService, "wait_for_user", wait)

    await user_routes._quiesce_user_jobs(db, user_id)

    cancel.assert_awaited_once_with(run_id)
    stop_shells.assert_awaited_once_with(user_id)
    cancel_titles.assert_awaited_once_with(user_id)
    wait.assert_awaited_once_with(user_id)
    assert db.execute.await_count == 4
    assert "memory_dream_runs" in str(db.execute.await_args_list[0].args[0])
    assert "shell_jobs" in str(db.execute.await_args_list[1].args[0])
    assert "project_plan_executions" in str(db.execute.await_args_list[2].args[0])
    assert "agent_runs" in str(db.execute.await_args_list[3].args[0])


async def test_quiesce_continues_after_terminal_coding_race(monkeypatch) -> None:
    user_id = uuid4()
    projects = [
        Project(id=uuid4(), user_id=user_id, name="Project 1"),
        Project(id=uuid4(), user_id=user_id, name="Project 2"),
    ]
    db = AsyncMock(spec=AsyncSession)
    runs = MagicMock()
    runs.all.return_value = []
    db.scalars.return_value = runs
    coding = MagicMock()
    coding.all.return_value = [(uuid4(), projects[0]), (uuid4(), projects[1])]
    db.execute.side_effect = [MagicMock(), MagicMock(), coding, MagicMock()]
    cancel = AsyncMock(
        side_effect=[
            user_routes.ProjectCodingError("project.executionNotCancellable"),
            None,
        ]
    )
    monkeypatch.setattr(user_routes.ProjectCodingService, "cancel", cancel)
    monkeypatch.setattr(user_routes.AgentRuntime, "cancel_and_wait_user_title_tasks", AsyncMock())
    monkeypatch.setattr(user_routes.DreamingService, "wait_for_user", AsyncMock())

    await user_routes._quiesce_user_jobs(db, user_id)

    assert cancel.await_count == 2


async def test_change_password_verifies_current_and_revokes_sessions(monkeypatch) -> None:
    user = _user()
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = user
    monkeypatch.setattr(user_routes, "verify_password", lambda password, _hash: password == "old")
    monkeypatch.setattr(user_routes, "hash_password", lambda _password: "new-hash")
    revoke = AsyncMock()
    monkeypatch.setattr(user_routes, "revoke_login_sessions", revoke)

    await user_routes.change_password(
        user_routes.PasswordChangeRequest(current_password="old", new_password="new-password"),
        user,
        db,
    )

    assert user.password_hash == "new-hash"
    revoke.assert_awaited_once_with(db, user.id)
    db.commit.assert_awaited_once()


async def test_change_password_rejects_invalid_current_password(monkeypatch) -> None:
    user = _user()
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = user
    monkeypatch.setattr(user_routes, "verify_password", lambda _password, _hash: False)

    with pytest.raises(ApiError) as exc_info:
        await user_routes.change_password(
            user_routes.PasswordChangeRequest(
                current_password="wrong", new_password="new-password"
            ),
            user,
            db,
        )

    assert exc_info.value.code == "auth.currentPasswordInvalid"
    db.commit.assert_not_awaited()


async def test_admin_password_reset_revokes_sessions(monkeypatch) -> None:
    target = _user(password_hash=None)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = target
    monkeypatch.setattr(user_routes, "hash_password", lambda _password: "reset-hash")
    revoke = AsyncMock()
    monkeypatch.setattr(user_routes, "revoke_login_sessions", revoke)

    await user_routes.reset_password(
        target.id,
        user_routes.PasswordResetRequest(password="reset-password"),
        _user(admin=True),
        db,
    )

    assert target.password_hash == "reset-hash"
    revoke.assert_awaited_once_with(db, target.id)


async def test_delete_requires_deactivation() -> None:
    admin = _user(admin=True)
    target = _user(active=True)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = target

    with pytest.raises(ApiError) as exc_info:
        await user_routes.delete_user(target.id, admin, db)

    assert exc_info.value.code == "user.deactivateBeforeDelete"
    db.delete.assert_not_awaited()


async def test_delete_removes_database_and_storage(monkeypatch, tmp_path: Path) -> None:
    admin = _user(admin=True)
    target = _user(active=False)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = target
    session_result = MagicMock()
    session_result.all.return_value = [(uuid4(), None)]
    db.execute.return_value = session_result
    project_result = MagicMock()
    project_result.all.return_value = []
    db.scalars.return_value = project_result
    session_storage = MagicMock()
    session_storage.trash_session.return_value = tmp_path / "session-trash"
    quiesce = AsyncMock()
    monkeypatch.setattr(user_routes, "SessionStorage", lambda: session_storage)
    monkeypatch.setattr(user_routes, "_shielded_quiesce", quiesce)

    await user_routes.delete_user(target.id, admin, db)

    db.delete.assert_awaited_once_with(target)
    db.commit.assert_awaited_once()
    quiesce.assert_awaited_once_with(db, target.id)
    session_storage.purge_trashed.assert_called_once()
    session_storage.forget_sessions.assert_called_once_with([session_result.all.return_value[0][0]])


async def test_delete_restores_earlier_storage_when_later_trash_fails(
    monkeypatch, tmp_path: Path
) -> None:
    admin = _user(admin=True)
    target = _user(active=False)
    original_user_id = target.id
    sessions = [(uuid4(), uuid4()), (uuid4(), None)]
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = target
    session_result = MagicMock()
    session_result.all.return_value = sessions
    db.execute.return_value = session_result
    project_result = MagicMock()
    project_result.all.return_value = [sessions[0][1]]
    db.scalars.return_value = project_result
    session_storage = MagicMock()
    first_trash = tmp_path / "first-trash"
    session_storage.trash_project.return_value = first_trash
    session_storage.trash_session.side_effect = OSError("storage failed")
    monkeypatch.setattr(user_routes, "SessionStorage", lambda: session_storage)
    monkeypatch.setattr(user_routes, "_shielded_quiesce", AsyncMock())

    async def expire_user() -> None:
        target.id = None

    db.rollback.side_effect = expire_user

    with pytest.raises(OSError, match="storage failed"):
        await user_routes.delete_user(original_user_id, admin, db)

    db.rollback.assert_awaited_once()
    session_storage.restore_project.assert_called_once_with(sessions[0][1], first_trash)


async def test_delete_does_not_restore_storage_when_cancelled_commit_succeeds(
    monkeypatch, tmp_path: Path
) -> None:
    admin = _user(admin=True)
    target = _user(active=False)
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = target
    session_result = MagicMock()
    session_result.all.return_value = []
    db.execute.return_value = session_result
    project_result = MagicMock()
    project_result.all.return_value = []
    db.scalars.return_value = project_result
    commit_started = asyncio.Event()
    finish_commit = asyncio.Event()

    async def commit() -> None:
        commit_started.set()
        await finish_commit.wait()

    db.commit.side_effect = commit
    session_storage = MagicMock()
    monkeypatch.setattr(user_routes, "SessionStorage", lambda: session_storage)
    monkeypatch.setattr(user_routes, "_shielded_quiesce", AsyncMock())

    task = asyncio.create_task(user_routes.delete_user(target.id, admin, db))
    await commit_started.wait()
    task.cancel()
    finish_commit.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    session_storage.restore_session.assert_not_called()


async def test_delete_restores_project_when_cancelled_during_trash(
    monkeypatch, tmp_path: Path
) -> None:
    admin = _user(admin=True)
    target = _user(active=False)
    project_id = uuid4()
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = target
    session_result = MagicMock()
    session_result.all.return_value = []
    db.execute.return_value = session_result
    project_result = MagicMock()
    project_result.all.return_value = [project_id]
    db.scalars.return_value = project_result
    started, finish = threading.Event(), threading.Event()
    trashed = tmp_path / "project-trash"
    session_storage = MagicMock()

    def trash_project(_project_id):
        started.set()
        finish.wait()
        return trashed

    session_storage.trash_project.side_effect = trash_project
    monkeypatch.setattr(user_routes, "SessionStorage", lambda: session_storage)
    monkeypatch.setattr(user_routes, "_shielded_quiesce", AsyncMock())

    task = asyncio.create_task(user_routes.delete_user(target.id, admin, db))
    await asyncio.to_thread(started.wait)
    task.cancel()
    finish.set()

    with pytest.raises(asyncio.CancelledError):
        await task

    session_storage.restore_project.assert_called_once_with(project_id, trashed)
    db.rollback.assert_awaited_once()


async def test_delete_restores_standalone_session_when_cancelled_during_trash(
    monkeypatch, tmp_path: Path
) -> None:
    admin = _user(admin=True)
    target = _user(active=False)
    session_id = uuid4()
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = target
    session_result = MagicMock()
    session_result.all.return_value = [(session_id, None)]
    db.execute.return_value = session_result
    project_result = MagicMock()
    project_result.all.return_value = []
    db.scalars.return_value = project_result
    started, finish = threading.Event(), threading.Event()
    trashed = tmp_path / "session-trash"
    session_storage = MagicMock()

    def trash_session(_session_id, _project_id):
        started.set()
        finish.wait()
        return trashed

    session_storage.trash_session.side_effect = trash_session
    monkeypatch.setattr(user_routes, "SessionStorage", lambda: session_storage)
    monkeypatch.setattr(user_routes, "_shielded_quiesce", AsyncMock())

    task = asyncio.create_task(user_routes.delete_user(target.id, admin, db))
    await asyncio.to_thread(started.wait)
    task.cancel()
    finish.set()

    with pytest.raises(asyncio.CancelledError):
        await task

    session_storage.restore_session.assert_called_once_with(session_id, trashed)
    db.rollback.assert_awaited_once()


def test_static_password_route_precedes_dynamic_route() -> None:
    paths = [route.path for route in user_routes.router.routes]
    assert paths.index("/users/me/password") < paths.index("/users/{user_id}/password")
