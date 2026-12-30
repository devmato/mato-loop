import asyncio
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import MetaData, insert, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

import mato_loop_backend.config as config_module
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.models import (
    AgentRun,
    ChatSession,
    PermissionGrant,
    SettingRecord,
)
from mato_loop_backend.settings import GENERAL_PROFILE_ID


async def _create_database(url: str, name: str) -> None:
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    async with engine.connect() as connection:
        await connection.execute(text(f'CREATE DATABASE "{name}"'))
    await engine.dispose()


async def _drop_database(url: str, name: str) -> None:
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    async with engine.connect() as connection:
        await connection.execute(
            text(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = :name AND pid <> pg_backend_pid()"
            ),
            {"name": name},
        )
        await connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
    await engine.dispose()


async def _seed_database(url: str):
    custom_profile_id = uuid4()
    integration_id = uuid4()
    integration_profile_id = uuid5(NAMESPACE_URL, f"matoloop:tbs-desk:{integration_id}")
    user_id = uuid4()
    session_id = uuid4()
    integration_session_id = uuid4()
    queued_run_id = uuid4()
    completed_run_id = uuid4()
    engine = create_async_engine(url, poolclass=NullPool)
    metadata = MetaData()
    async with engine.begin() as connection:
        await connection.run_sync(
            lambda sync_connection: metadata.reflect(
                sync_connection,
                only=(
                    "user_accounts",
                    "settings",
                    "chat_sessions",
                    "agent_runs",
                    "permission_grants",
                ),
            )
        )
        users = metadata.tables["user_accounts"]
        settings = metadata.tables["settings"]
        sessions = metadata.tables["chat_sessions"]
        runs = metadata.tables["agent_runs"]
        grants = metadata.tables["permission_grants"]

        await connection.execute(
            insert(users).values(id=user_id, username="migration-test")
        )
        global_settings_id = await connection.scalar(
            select(settings.c.id).where(
                settings.c.key == "agent-profiles",
                settings.c.user_id.is_(None),
            )
        )
        assert global_settings_id is not None
        await connection.execute(
            update(settings)
            .where(settings.c.id == global_settings_id)
            .values(
                data={
                    "profiles": [{"id": str(custom_profile_id), "name": "Global"}]
                }
            )
        )
        await connection.execute(
            insert(settings),
            [
                {
                    "id": uuid4(),
                    "key": "agent-profiles",
                    "user_id": user_id,
                    "data": {
                        "profiles": [
                            {"id": str(custom_profile_id), "name": "Personal"}
                        ]
                    },
                },
                {
                    "id": uuid4(),
                    "key": "integrations",
                    "user_id": user_id,
                    "data": {
                        "instances": [
                            {"id": str(integration_id), "adapter_type": "tbs-desk"}
                        ]
                    },
                },
            ],
        )
        session_defaults = {
            "title": "Test",
            "session_type": "chat",
            "title_generation_status": "pending",
            "is_pinned": False,
            "memory_mode": "full",
            "web_search_policy": "available",
            "private_integration_data_used": False,
        }
        await connection.execute(
            insert(sessions),
            [
                {
                    **session_defaults,
                    "id": session_id,
                    "user_id": user_id,
                    "agent_profile_id": custom_profile_id,
                },
                {
                    **session_defaults,
                    "id": integration_session_id,
                    "user_id": user_id,
                    "agent_profile_id": integration_profile_id,
                },
            ],
        )
        run_defaults = {
            "trust_level": "public",
            "pseudonymization_enabled": False,
            "execution_operations": [],
        }
        await connection.execute(
            insert(runs),
            [
                {
                    **run_defaults,
                    "id": queued_run_id,
                    "session_id": session_id,
                    "agent_profile_id": custom_profile_id,
                    "status": "queued",
                },
                {
                    **run_defaults,
                    "id": completed_run_id,
                    "session_id": session_id,
                    "agent_profile_id": custom_profile_id,
                    "status": "completed",
                },
            ],
        )
        await connection.execute(
            insert(grants),
            [
                {
                    "id": uuid4(),
                    "session_id": session_id,
                    "capability": "filesystem.read",
                    "resource_type": "path",
                    "resource_scope": "/tmp",
                    "agent_profile_id": custom_profile_id,
                },
                {
                    "id": uuid4(),
                    "session_id": session_id,
                    "capability": "filesystem.read",
                    "resource_type": "path",
                    "resource_scope": "/data",
                    "agent_profile_id": GENERAL_PROFILE_ID,
                },
                {
                    "id": uuid4(),
                    "session_id": integration_session_id,
                    "capability": "support.read",
                    "resource_type": "network_service",
                    "resource_scope": str(integration_id),
                    "agent_profile_id": integration_profile_id,
                },
            ],
        )
    await engine.dispose()
    return (
        custom_profile_id,
        integration_profile_id,
        user_id,
        session_id,
        integration_session_id,
        queued_run_id,
        completed_run_id,
    )


async def _check_group_upgrade(url, *, seed=False, custom=False):
    from mato_loop_backend.group_access import FULL_ACCESS, group_access
    from mato_loop_backend.models import UserAccount

    engine = create_async_engine(url, poolclass=NullPool)
    async with async_sessionmaker(engine)() as db:
        if seed:
            await db.execute(text("INSERT INTO user_accounts (id, username, is_admin) VALUES (:id, :name, :admin)"), [
                {"id": uuid4(), "name": "group-admin", "admin": True},
                {"id": uuid4(), "name": "group-user", "admin": False},
            ])
            await db.commit()
        else:
            owner = await db.scalar(select(UserAccount).where(UserAccount.username == "group-user"))
            assert owner.group_id == "user"
            expected = FULL_ACCESS.model_copy(update={
                "personalProviders": custom, "toolRules": False, "personalMcp": False,
                "skills": not custom, "sessionTemplates": not custom,
            })
            assert await group_access(db, owner.id) == expected
            assert await db.scalar(select(UserAccount.username).where(UserAccount.is_admin.is_(True))) == "group-admin"
    await engine.dispose()


async def _restrict_group_settings(url):
    from mato_loop_backend.models.account import UserGroup

    engine = create_async_engine(url, poolclass=NullPool)
    async with async_sessionmaker(engine)() as db:
        group = await db.get(UserGroup, "user")
        group.permissions = {**group.permissions, "skills": False}
        for key, field, value in [("ai", "personal_providers_enabled", True), ("session-templates", "personal_settings_enabled", False)]:
            record = await db.scalar(select(SettingRecord).where(SettingRecord.key == key, SettingRecord.user_id.is_(None)))
            if record is None:
                db.add(SettingRecord(key=key, data={field: value}))
            else:
                record.data = {**record.data, field: value}
        await db.commit()
    await engine.dispose()


async def _read_database(url: str, ids):
    (
        custom_profile_id,
        integration_profile_id,
        user_id,
        session_id,
        integration_session_id,
        queued_run_id,
        completed_run_id,
    ) = ids
    engine = create_async_engine(url, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        settings = (
            await db.execute(
                select(SettingRecord).where(SettingRecord.key == "agent-profiles")
            )
        ).scalars().all()
        session_profile_id = await db.scalar(
            select(ChatSession.agent_profile_id).where(ChatSession.id == session_id)
        )
        integration_session_profile_id = await db.scalar(
            select(ChatSession.agent_profile_id).where(
                ChatSession.id == integration_session_id
            )
        )
        run_profiles = dict(
            (await db.execute(select(AgentRun.id, AgentRun.agent_profile_id))).all()
        )
        grant_profiles = set(
            (await db.scalars(select(PermissionGrant.agent_profile_id))).all()
        )
    await engine.dispose()
    global_settings = next(record for record in settings if record.user_id is None)
    personal_settings = next(record for record in settings if record.user_id == user_id)
    return {
        "global_names": [profile["name"] for profile in global_settings.data["profiles"]],
        "personal_profiles": personal_settings.data["profiles"],
        "session_profile_id": session_profile_id,
        "integration_session_profile_id": integration_session_profile_id,
        "integration_profile_id": integration_profile_id,
        "queued_profile_id": run_profiles[queued_run_id],
        "completed_profile_id": run_profiles[completed_run_id],
        "grant_profiles": grant_profiles,
        "custom_profile_id": custom_profile_id,
    }


@pytest.fixture
def migration_database(request, monkeypatch):
    if not request.config.getoption("--profile-migration-db"):
        pytest.skip("requires the development PostgreSQL database")

    backend_dir = Path(__file__).resolve().parents[1]
    database_name = f"profile_migration_{uuid4().hex}"
    base_url = get_runtime_config().database_url
    test_url = make_url(base_url).set(database=database_name).render_as_string(hide_password=False)
    asyncio.run(_create_database(base_url, database_name))
    monkeypatch.setattr(
        config_module,
        "get_runtime_config",
        lambda: get_runtime_config().model_copy(update={"database_url": test_url}),
    )
    # Do not let Alembic replace the test process's log handlers.
    alembic_config = Config()
    alembic_config.set_main_option("script_location", str(backend_dir / "alembic"))

    try:
        yield alembic_config, test_url
    finally:
        asyncio.run(_drop_database(base_url, database_name))


async def _check_group_routes(url, monkeypatch):
    from unittest.mock import AsyncMock

    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from mato_loop_backend.api.router import api_router
    from mato_loop_backend.db.session import get_db_session
    from mato_loop_backend.execution import provisioning
    from mato_loop_backend.group_access import group_access
    from mato_loop_backend.models.account import GroupChange, UserAccount
    from mato_loop_backend.security import require_user
    from mato_loop_backend.sessions.templates import load_template
    from mato_loop_backend.settings.effective import (
        load_effective_agent_profiles,
        load_effective_tools,
    )

    engine = create_async_engine(url, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    reconcile = AsyncMock()
    monkeypatch.setattr(provisioning, "reconcile_computer_access", reconcile)
    app = FastAPI()
    app.include_router(api_router)
    async with factory() as db, AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        admin = await db.scalar(select(UserAccount).where(UserAccount.is_admin))
        user = await db.scalar(select(UserAccount).where(~UserAccount.is_admin))
        app.dependency_overrides[get_db_session] = lambda: db
        app.dependency_overrides[require_user] = lambda: admin
        path = "/users/groups"
        groups = (await client.get(path)).json()
        assert [item["id"] for item in groups["groups"]] == ["admin", "user"]
        body = {"name": "Support", "permissions": {"profiles": [str(GENERAL_PROFILE_ID)], "web": True}}
        assert (await client.put(f"{path}/admin", json={**body, "expected": body})).status_code == 409
        assert (await client.patch(f"/users/{admin.id}", json={"group_id": "user"})).status_code == 409
        group_id = (await client.post(path, json=body)).json()["id"]
        assert (await client.patch(f"/users/{user.id}", json={"group_id": group_id})).json()["groupId"] == group_id
        reconcile.assert_awaited_once_with({user.id})
        assert (await client.delete(f"{path}/{group_id}")).status_code == 409
        assert (await group_access(db, user.id)).web
        edit = {**body, "expected": body, "permissions": {**body["permissions"], "web": False}}
        assert (await client.put(f"{path}/{group_id}", json=edit)).status_code == 200
        stale = await client.put(f"{path}/{group_id}", json={**body, "expected": body, "name": "Helpdesk"})
        assert stale.status_code == 409 and stale.json()["detail"] == "group.changed"
        assert not (await load_effective_tools(db, user.id)).tool_availability["webfetch"]
        profiles = await load_effective_agent_profiles(db, user.id)
        assert [p.id for p in profiles.profiles] == [GENERAL_PROFILE_ID]
        assert (await load_template(db, user.id, None)).agent_ids == [GENERAL_PROFILE_ID]
        assert await db.scalar(select(GroupChange.id).where(GroupChange.user_id == user.id))
        app.dependency_overrides[require_user] = lambda: user
        assert (await client.get(path)).status_code == 403
        assert (await client.get("/projects")).status_code == 403
        assert (await client.get("/memories")).status_code == 403
        assert (await client.get("/personal-variables")).status_code == 403
        assert (await client.get("/automations")).status_code == 403
        assert (await client.post("/execution-agents", json={"alias": "Test"})).status_code == 403
    await engine.dispose()


def test_group_upgrade(migration_database, monkeypatch):
    config, url = migration_database
    command.upgrade(config, "51ae92c8eb65")
    asyncio.run(_check_group_upgrade(url, seed=True))
    command.upgrade(config, "head")
    asyncio.run(_check_group_upgrade(url))
    command.downgrade(config, "51ae92c8eb65")
    command.upgrade(config, "6a0cccde356f")
    asyncio.run(_restrict_group_settings(url))
    command.upgrade(config, "head")
    asyncio.run(_check_group_upgrade(url, custom=True))
    asyncio.run(_check_group_routes(url, monkeypatch))


def test_agent_profile_migration_resets_representative_data(migration_database) -> None:
    alembic_config, test_url = migration_database
    command.upgrade(alembic_config, "012558511db3")
    ids = asyncio.run(_seed_database(test_url))
    # Test the profile reset itself, before ab5df5b19220 intentionally revokes all grants.
    command.upgrade(alembic_config, "8cf1ced587b7")
    for upgraded in (True, False):
        if not upgraded:
            command.downgrade(alembic_config, "012558511db3")
        result = asyncio.run(_read_database(test_url, ids))

        assert result["global_names"] == ([] if upgraded else ["Allgemein", "Plan", "Build"])
        assert result["personal_profiles"] == []
        assert result["session_profile_id"] == GENERAL_PROFILE_ID
        assert result["integration_session_profile_id"] == result["integration_profile_id"]
        assert result["queued_profile_id"] == GENERAL_PROFILE_ID
        assert result["completed_profile_id"] == result["custom_profile_id"]
        assert result["grant_profiles"] == {
            GENERAL_PROFILE_ID,
            result["integration_profile_id"],
        }
