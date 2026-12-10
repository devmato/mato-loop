import importlib.util
from pathlib import Path


def _migration_module(filename="601278fe1db7_unify_tool_policy_defaults.py"):
    path = (
        Path(__file__).parents[1]
        / "alembic/versions" / filename
    )
    spec = importlib.util.spec_from_file_location("tool_policy_migration", path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def test_browser_policy_reset_reaches_profiles_connections_and_resources():
    migration = _migration_module("6b6ce77be67f_browser_permissions.py")
    assert migration._document({
        "profiles": [{"overrides": {"privatePermissions": {"policies": {"browser.read": "auto", "filesystem.read": "disabled"}}}}],
        "instances": [{"profile_permissions": {"build": {"public_permissions": {
            "policies": {"browser.write": "ask", "browser.use": "auto"},
            "resource_policies": {"page": {"browser.read": "disabled"}},
        }}}}],
        "builtin_access_overrides": {"build": {"private_permissions": {
            "integration_policies": {"connection": {"browser.write": "auto", "browser.code": "ask"}},
        }}},
    }) == {
        "profiles": [{"overrides": {"privatePermissions": {"policies": {"filesystem.read": "disabled"}}}}],
        "instances": [{"profile_permissions": {"build": {"public_permissions": {
            "policies": {},
            "resource_policies": {"page": {}},
        }}}}],
        "builtin_access_overrides": {"build": {"private_permissions": {
            "integration_policies": {"connection": {}},
        }}},
    }


def test_shell_delete_split_preserves_explicit_overrides_only():
    migration = _migration_module("fae8e3fac872_split_shell_delete.py")
    assert migration._copy_shell_delete_policy({
        "profiles": [{"privatePermissions": {"policies": {"shell.write": "disabled"}}}],
        "builtin_access_overrides": {"build": {"public_permissions": {
            "policies": {"shell.write": "ask", "shell.delete": "auto"},
        }}},
        "private_permissions": {"policies": {}},
    }) == {
        "profiles": [{"privatePermissions": {"policies": {"shell.write": "disabled", "shell.delete": "disabled"}}}],
        "builtin_access_overrides": {"build": {"public_permissions": {
            "policies": {"shell.write": "ask", "shell.delete": "auto"},
        }}},
        "private_permissions": {"policies": {}},
    }


def test_mcp_name_restrictions_move_to_stable_connection_resources():
    from uuid import UUID, uuid4

    from mato_loop_backend.integrations.mcp.adapter import mcp_model_tool_name, mcp_resource_key
    from mato_loop_backend.settings.effective import apply_integration_permissions
    from mato_loop_backend.settings.models import IntegrationSettings, ToolSettings

    migration = _migration_module("c0d8c740723e_mcp_tool_restrictions.py")
    connection, owner, other = str(uuid4()), uuid4(), uuid4()
    base, child, allowed = (str(uuid4()) for _ in range(3))

    names = {name: mcp_model_tool_name(UUID(connection), name) for name in ("global", "profile")}
    resources = {name: mcp_resource_key(name) for name in names}
    rows = [
        {"key": "tools", "user_id": None, "data": {"tool_availability": {names["global"]: False, "read": False, "mcp_unknown": False}}},
        {"key": "integrations", "user_id": owner, "data": {"instances": [{
            "id": connection, "name": "SonoBin", "integration_type": "music", "adapter_type": "sonobin",
            "config": {"tools": [{"name": name} for name in names]},
            "permissions": {"resourceAvailability": {resources["global"]: True}},
            "profile_permissions": {child: {"resourceAvailability": {resources["global"]: True, resources["profile"]: True}}},
        }]}},
        {"key": "agent-profiles", "user_id": None, "data": {
            "builtin_access_overrides": {base: {"toolAvailability": {names["profile"]: False}}},
        }},
        {"key": "agent-profiles", "user_id": owner, "data": {"profiles": [
            {"id": child, "base_profile_id": base, "overrides": {}},
            {"id": allowed, "base_profile_id": base, "overrides": {"toolAvailability": {names["profile"]: True}}},
        ]}},
        {"key": "agent-profiles", "user_id": other, "data": {"profiles": [
            {"id": str(uuid4()), "base_profile_id": base, "overrides": {"toolAvailability": {names["profile"]: False}}},
        ]}},
    ]
    migrated = migration.migrate_settings(rows)
    instance = migrated[1]["data"]["instances"][0]
    assert (migrated[0]["data"]["tool_availability"], instance["permissions"]["resourceAvailability"],
            instance["profile_permissions"], migrated[2]["data"], migrated[3]["data"]) == (
        {"read": False, "mcp_unknown": False}, {resources["global"]: False},
        {base: {"resourceAvailability": {resources["global"]: False, resources["profile"]: False}},
         child: {"resourceAvailability": {resources["global"]: False, resources["profile"]: False}},
         allowed: {"resourceAvailability": {resources["global"]: False, resources["profile"]: True}}},
        {"builtin_access_overrides": {base: {"toolAvailability": {}}}},
        {"profiles": [{"id": child, "base_profile_id": base, "overrides": {}},
                      {"id": allowed, "base_profile_id": base, "overrides": {"toolAvailability": {}}}]},
    )
    tools = ToolSettings()
    apply_integration_permissions(
        tools, IntegrationSettings.model_validate(migrated[1]["data"]), uuid4(), base_profile_id=UUID(base),
    )
    assert tools.permissions.resource_availability[connection][resources["profile"]] is False


async def test_identity_switch_migration_preserves_effective_denials(monkeypatch):
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from mato_loop_backend.permissions.resolution import tool_execution_policy
    from mato_loop_backend.settings import (
        GENERAL_PROFILE_ID,
        AgentProfilesSettings,
        IntegrationSettings,
        SettingsStore,
        ToolSettings,
        TrustLevel,
        UserAgentProfilesSettings,
    )
    from mato_loop_backend.settings.effective import load_agent_profile_tools

    migration = _migration_module("4588bdbaddf6_migrate_identity_tool_switches.py")
    owner, child, other = uuid4(), uuid4(), uuid4()
    identity, profile = "settings.agent_identity.update", "settings.user_profile.update"
    rows = migration.migrate_settings([
        {"key": "tools", "user_id": None, "data": {
            "personal_settings_enabled": True,
            "toolAvailability": {"update_agent_identity": False, "update_user_profile": True, "read": False},
            "privatePermissions": {"policies": {identity: "ask"}},
        }},
        {"key": "tools", "user_id": owner, "data": {"tool_availability": {"update_user_profile": False}}},
        {"key": "agent-profiles", "user_id": None, "data": {
            "builtin_access_overrides": {str(GENERAL_PROFILE_ID): {
                "tool_availability": {"update_user_profile": False},
                "public_permissions": {"policies": {identity: "auto", profile: "ask"}},
            }},
        }},
        {"key": "agent-profiles", "user_id": owner, "data": {"profiles": [
            {"id": str(child), "name": "Derived", "description": "", "baseProfileId": str(GENERAL_PROFILE_ID),
             "overrides": {"toolAvailability": {"update_user_profile": True},
                           "privatePermissions": {"policies": {identity: "auto", profile: "auto"}}}},
            {"id": str(other), "name": "Unrestricted", "description": "", "baseProfileId": str(GENERAL_PROFILE_ID),
             "overrides": {}},
        ]}},
    ])
    tools = ToolSettings.model_validate(rows[0]["data"])
    instance = AgentProfilesSettings.model_validate(rows[2]["data"])
    personal = UserAgentProfilesSettings.model_validate(rows[3]["data"])
    assert tools.tool_availability == {"read": False}
    assert rows[1]["data"] == {"tool_availability": {}}  # User tool settings never applied these switches.
    assert instance.builtin_access_overrides[GENERAL_PROFILE_ID].tool_availability == {}
    assert personal.profiles[0].overrides.tool_availability == {}
    assert profile not in tools.private_permissions.policies
    assert personal.profiles[1].overrides.model_dump(exclude_unset=True) == {}
    assert migration.migrate_settings(rows) == rows

    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=tools))
    monkeypatch.setattr(SettingsStore, "load_optional", AsyncMock(
        side_effect=lambda _db, model, **_kw: {AgentProfilesSettings: instance, UserAgentProfilesSettings: personal}.get(model),
    ))
    for trust in TrustLevel:
        for profile_id in (GENERAL_PROFILE_ID, child, other):
            effective, _ = await load_agent_profile_tools(None, owner, profile_id, trust, integrations=IntegrationSettings())
            assert tuple(tool_execution_policy(effective, key) for key in (identity, profile)) == ("disabled", "disabled")


def test_identity_migration_preserves_inherited_personal_update_policies():
    migration = _migration_module("4588bdbaddf6_migrate_identity_tool_switches.py")
    legacy = {"settings.personal.update": "disabled"}
    identity, profile = "settings.agent_identity.update", "settings.user_profile.update"
    rows = migration.migrate_settings([
        {"key": "tools", "user_id": None, "data": {
            "privatePermissions": {"policies": legacy},
            "public_permission_preset": "auto_all",
            "public_permissions": {"policies": {"settings.personal.update": "ask"}},
        }},
        {"key": "agent-profiles", "user_id": "owner", "data": {"profiles": [{"overrides": {
            "privatePermissions": {"policies": {identity: "auto"}},
            "publicPermissions": {"policies": {profile: "auto"}},
        }}]}},
    ])
    global_settings = rows[0]["data"]
    overrides = rows[1]["data"]["profiles"][0]["overrides"]
    assert (
        global_settings["privatePermissions"]["policies"], global_settings["public_permissions"]["policies"],
        overrides["privatePermissions"]["policies"], overrides["publicPermissions"]["policies"],
        migration.migrate_settings(rows) == rows,
    ) == ({**legacy, identity: "disabled", profile: "disabled"},
          {"settings.personal.update": "ask", identity: "ask", profile: "ask"},
          {identity: "disabled"}, {profile: "ask"}, True)


def test_migration_applies_new_defaults_and_preserves_custom_overrides() -> None:
    migration = _migration_module()

    migrated = migration._migrate_tool_data(
        {
            "private_permissions": {
                "policies": {
                    "calendar.read": "ask",
                    "calendar.write": "auto",
                    "network.fetch.public": "auto",
                    "network.fetch.private": "ask",
                }
            },
            "public_permissions": {
                "policies": {
                    "calendar.read": "disabled",
                    "network.fetch.public": "disabled",
                    "network.fetch.private": "auto",
                }
            },
            "resource_availability": {
                "webfetch": {
                    "network.fetch.public": True,
                    "network.fetch.private": True,
                }
            },
        }
    )

    assert migrated["private_permissions"]["policies"] == {
        "calendar.write": "auto"
    }
    assert migrated["public_permissions"]["policies"] == {
        "calendar.read": "disabled",
        "network.fetch": "disabled",
    }
    assert migrated["web_fetch"]["public_addresses_only"] is False
    assert "resource_availability" not in migrated


def test_migration_updates_reserved_profiles_without_touching_custom_profiles() -> None:
    migration = _migration_module()
    migrated = migration._migrate_profiles_data(
        {
            "profiles": [
                {
                    "id": migration.BUILD_AGENT_PROFILE_ID,
                    "private_permissions": {
                        "policies": {"filesystem.write": "auto"}
                    },
                    "public_permissions": {
                        "policies": {"shell.write": "auto"}
                    },
                },
                {
                    "id": "custom",
                    "private_permissions": {
                        "policies": {
                            "network.fetch.public": "auto",
                            "network.fetch.private": "disabled",
                        }
                    },
                    "public_permissions": {},
                },
            ]
        },
        upgrade=True,
    )

    assert migrated["profiles"][0]["private_permissions"]["policies"] == {}
    assert migrated["profiles"][0]["public_permissions"]["policies"] == {}
    assert migrated["profiles"][1]["private_permissions"]["policies"] == {
        "network.fetch": "disabled"
    }


def test_downgrade_restores_split_fetch_configuration() -> None:
    migration = _migration_module()
    downgraded = migration._downgrade_tool_data(
        {
            "private_permissions": {"policies": {"network.fetch": "auto"}},
            "public_permissions": {"policies": {"network.fetch": "ask"}},
            "web_fetch": {"public_addresses_only": False},
        }
    )

    assert downgraded["private_permissions"]["policies"] == {
        "network.fetch.public": "auto",
        "network.fetch.private": "auto",
    }
    assert downgraded["public_permissions"]["policies"] == {
        "network.fetch.public": "ask",
        "network.fetch.private": "ask",
    }
    assert downgraded["resource_availability"]["webfetch"] == {
        "network.fetch.public": True,
        "network.fetch.private": True,
    }
