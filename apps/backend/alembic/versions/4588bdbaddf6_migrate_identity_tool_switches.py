"""Migrate identity tool switches

Revision ID: 4588bdbaddf6
Revises: 28de91bd241e
Create Date: 2026-12-10 08:05:48.431939
"""

from collections.abc import Sequence
from copy import deepcopy

from alembic import op
import sqlalchemy as sa


revision: str = '4588bdbaddf6'
down_revision: str | None = '28de91bd241e'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_POLICIES = {
    "update_agent_identity": "settings.agent_identity.update",
    "update_user_profile": "settings.user_profile.update",
}
_PERSONAL_UPDATE = "settings.personal.update"
_POLICY_ORDER = ("auto", "ask", "disabled")


def _remove_switches(document: dict) -> set[str]:
    disabled = set()
    for field in ("tool_availability", "toolAvailability"):
        availability = document.get(field)
        if isinstance(availability, dict):
            for name, capability in _POLICIES.items():
                if availability.pop(name, None) is False:
                    disabled.add(capability)
    return disabled


def _disable(document: dict, local: set[str], inherited: set[str], defaults: dict,
             parent: dict | None = None) -> dict:
    effective = {}
    for snake, camel in (("private_permissions", "privatePermissions"), ("public_permissions", "publicPermissions")):
        parent_before, parent_after = (parent or {}).get(snake, ({}, {}))
        # An explicit profile policy would override a migrated global or base-profile denial.
        for field in ([key for key in (snake, camel) if key in document] or [snake]):
            policies = (document.get(field) or {}).get("policies", {})
            disabled = local | (inherited & policies.keys())
            updates = dict.fromkeys(disabled, "disabled")
            before = {**parent_before, **policies, **updates}
            after = {**parent_after, **policies, **updates}
            gate = before.get(_PERSONAL_UPDATE)
            if gate in _POLICY_ORDER:
                for capability in _POLICIES.values():
                    desired = max(before.get(capability, defaults[snake]), gate, key=_POLICY_ORDER.index)
                    if desired != after.get(capability, defaults[snake]):
                        updates[capability] = desired
            if updates:
                branch = document.get(field) or {}
                document[field] = branch
                branch.setdefault("policies", {}).update(updates)
            effective[snake] = before, {**after, **updates}
    return effective


def migrate_settings(source: list[dict]) -> list[dict]:
    rows = deepcopy(source)
    global_disabled = set()
    global_policies = {}
    defaults = dict.fromkeys(("private_permissions", "public_permissions"), "ask")
    bases = {}
    for row in rows:
        document = row["data"]
        if row["key"] == "tools":
            disabled = _remove_switches(document)
            if row["user_id"] is None:
                global_disabled = disabled
                for trust in ("private", "public"):
                    preset = document.get(f"{trust}_permission_preset", document.get(f"{trust}PermissionPreset"))
                    if preset in {"ask_delete", "auto_all"}:
                        defaults[f"{trust}_permissions"] = "auto"
                global_policies = _disable(document, disabled, set(), defaults)
        elif row["key"] == "agent-profiles" and row["user_id"] is None:
            bases = document.get("builtin_access_overrides", {})

    base_disabled = {}
    base_policies = {}
    for profile_id, override in bases.items():
        disabled = _remove_switches(override)
        base_disabled[profile_id] = disabled
        base_policies[profile_id] = _disable(override, disabled, global_disabled, defaults, global_policies)

    for row in rows:
        if row["key"] != "agent-profiles":
            continue
        for profile in row["data"].get("profiles", []):
            override = profile.get("overrides", profile)
            disabled = _remove_switches(override)
            base_id = profile.get("base_profile_id", profile.get("baseProfileId"))
            _disable(override, disabled, global_disabled | base_disabled.get(base_id, set()), defaults,
                     base_policies.get(base_id, global_policies))
    return rows


def upgrade() -> None:
    settings = sa.table("settings", sa.column("id", sa.Uuid()), sa.column("key", sa.String()),
                        sa.column("user_id", sa.Uuid()), sa.column("data", sa.JSON()))
    bind = op.get_bind()
    before = [dict(row) for row in bind.execute(sa.select(settings).where(
        settings.c.key.in_(("tools", "agent-profiles"))
    )).mappings()]
    originals = {row["id"]: row["data"] for row in before}
    for row in migrate_settings(before):
        if row["data"] != originals[row["id"]]:
            bind.execute(settings.update().where(settings.c.id == row["id"]).values(data=row["data"]))


def downgrade() -> None:
    # Older versions honor the disabled policies; the original switches cannot be reconstructed.
    pass
