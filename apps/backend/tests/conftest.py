import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend import group_access
from mato_loop_backend.db.session import engine
from mato_loop_backend.settings import AgentRuntimeSettings, SettingsStore
from mato_loop_backend.settings.models import ModelDefaultsSettings, UserModelDefaultsSettings

_load = SettingsStore.load
_load_optional = SettingsStore.load_optional


@pytest.fixture(autouse=True)
def default_group_for_unit_doubles(monkeypatch):
    """Existing DB doubles lack group rows. Never stub access for a real connection."""
    load = group_access.group_access_map
    access = group_access.FULL_ACCESS

    def set_rights(**flags):
        nonlocal access
        access = group_access.FULL_ACCESS.model_copy(update=flags)

    async def resolve(db, user_ids):
        if issubclass(type(db), AsyncSession):
            return await load(db, user_ids)
        return dict.fromkeys(user_ids, access)

    monkeypatch.setattr(group_access, "group_access_map", resolve)
    return set_rights


@pytest.fixture(autouse=True)
async def release_shared_test_connections():
    # asyncpg connections belong to the function-scoped loop that opened them.
    # Background services may use the application pool even with a local test DB.
    yield
    if engine.pool.checkedin():
        await engine.dispose()


@pytest.fixture
def agent_signing_dir(tmp_path, monkeypatch):
    from mato_loop_backend.execution import signing

    monkeypatch.setattr(signing, "get_runtime_config", lambda: SimpleNamespace(secrets_dir=tmp_path))
    return tmp_path


@pytest.fixture
def skip_provider_backoff(monkeypatch):
    """Keep retry decisions intact without replacing the socket server's event-loop sleeps."""
    from mato_loop_backend.providers import service

    monkeypatch.setattr(service, "asyncio", Mock(wraps=asyncio, sleep=AsyncMock()))


@pytest.fixture
def no_active_voice(monkeypatch):
    """Keep existing session unit mocks independent of Realtime database admission."""
    from mato_loop_backend.voice import admission

    monkeypatch.setattr(admission, "active_connection", AsyncMock(return_value=None))
    monkeypatch.setattr(admission, "active_connections", AsyncMock(return_value=None))


@pytest.fixture
def skill_library(monkeypatch, tmp_path):
    import mato_loop_backend.skill_storage as storage
    from mato_loop_backend.settings import DEFAULT_SKILLS
    from mato_loop_backend.skills import default_package

    monkeypatch.setattr(storage, "get_runtime_config", lambda: SimpleNamespace(skills_dir=tmp_path / "skills"))
    for skill_id in DEFAULT_SKILLS:
        storage.SkillStorage().publish(None, skill_id, default_package(skill_id))
    return storage.SkillStorage()


def pytest_addoption(parser):
    parser.addoption("--voice-db", action="store_true", help="Run Realtime PostgreSQL integration tests")
    parser.addoption("--subagent-db", action="store_true", help="Run native session PostgreSQL integration tests")
    parser.addoption("--memory-db", action="store_true", help="Run memory approval PostgreSQL integration tests")
    parser.addoption(
        "--profile-migration-db",
        action="store_true",
        help="Run the agent profile migration against a temporary PostgreSQL database",
    )
    parser.addoption("--debug-db", action="store_true", help="Run debug MCP PostgreSQL integration tests")
    parser.addoption("--native-push-db", action="store_true", help="Run native push PostgreSQL integration tests")


@pytest.fixture
def mock_db_settings(monkeypatch):
    """Opt in to default settings when a test uses an incomplete database mock."""
    async def load_optional(session, settings_type, **kwargs):
        if isinstance(session, AsyncMock):
            record = session.scalar.return_value
            if settings_type in (ModelDefaultsSettings, UserModelDefaultsSettings) and getattr(record, "key", None) != settings_type.settings_key:
                return None
            if isinstance(record, AsyncMock) or (
                record is not None and not hasattr(record, "data")
            ):
                return None
        return await _load_optional(session, settings_type, **kwargs)

    async def load(session, settings_type, **kwargs):
        if (
            settings_type is AgentRuntimeSettings
            and isinstance(session, AsyncMock)
            and isinstance(session.scalar.return_value, AsyncMock)
        ):
            return AgentRuntimeSettings()
        return await _load(session, settings_type, **kwargs)

    monkeypatch.setattr(SettingsStore, "load_optional", load_optional)
    monkeypatch.setattr(SettingsStore, "load", load)
