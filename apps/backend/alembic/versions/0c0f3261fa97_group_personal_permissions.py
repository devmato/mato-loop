"""group personal permissions

Revision ID: 0c0f3261fa97
Revises: 6a0cccde356f
Create Date: 2026-12-30 08:48:54.826643
"""

from typing import Sequence, Union
from uuid import uuid4

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


revision: str = '0c0f3261fa97'
down_revision: Union[str, None] = '6a0cccde356f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_GATES = {
    'personalProviders': ('ai', 'personal_providers_enabled', False),
    'modelDefaults': ('model-defaults', 'personal_settings_enabled', True),
    'personalProfiles': ('agent-profiles', 'personal_agents_enabled', True),
    'personas': ('agent-identity', 'personal_personas_enabled', True),
    'skills': ('skills', 'personal_skills_enabled', True),
    'toolRules': ('tools', 'personal_settings_enabled', False),
    'sessionTemplates': ('session-templates', 'personal_settings_enabled', True),
}
_MCP = 'mcp_streamable_http'
_ALIASES = {'ai': 'personalProvidersEnabled', 'model-defaults': 'personalSettingsEnabled'}
groups = sa.table('user_groups', sa.column('id', sa.String), sa.column('permissions', JSONB))
settings = sa.table('settings', sa.column('id', sa.Uuid), sa.column('key', sa.String),
                    sa.column('user_id', sa.Uuid), sa.column('data', JSONB))


def _limits(documents: dict) -> dict:
    limits = {}
    for flag, (key, field, default) in _GATES.items():
        doc = documents.get(key, {})
        limits[flag] = doc.get(_ALIASES.get(key, field), doc.get(field, default)) is True
    general = documents.get('general', {})
    # Keep the operational disconnect in effect even for administrators.
    limits['personalComputers'] = general.get('personalComputersAllowed', general.get('personal_computers_allowed', True)) is True
    integrations = documents.get('integrations', {})
    limits['personalMcp'] = (
        integrations.get('adapter_availability', {}).get(_MCP) == 'full'
        and _MCP not in integrations.get('disabled_integration_adapter_types', [])
    )
    return limits


def _permissions(group_id: str, previous: dict, limits: dict) -> dict:
    if group_id == 'admin':
        return {**previous, 'sessionTemplates': True}
    return {**previous, **{
        flag: allowed and previous.get(flag, flag == 'sessionTemplates') is True
        for flag, allowed in limits.items()
    }}


def _documents(db) -> dict:
    keys = [key for key, _, _ in _GATES.values()] + ['general', 'integrations']
    return dict(db.execute(sa.select(settings.c.key, settings.c.data).where(
        settings.c.user_id.is_(None), settings.c.key.in_(keys),
    )).all())


def upgrade() -> None:
    db = op.get_bind()
    documents = _documents(db)
    limits = _limits(documents)
    for group_id, previous in db.execute(sa.select(groups)):
        db.execute(groups.update().where(groups.c.id == group_id).values(
            permissions=_permissions(group_id, previous, limits),
        ))
    for key, field, _ in _GATES.values():
        doc = documents.get(key, {})
        alias = _ALIASES.get(key, field)
        if field in doc or alias in doc:
            doc.pop(field, None)
            doc.pop(alias, None)
            db.execute(settings.update().where(settings.c.user_id.is_(None), settings.c.key == key).values(data=doc))
    doc = documents.get('integrations', {})
    availability = doc.get('adapter_availability', {})
    if availability.get(_MCP) in {'instance_only', 'full'}:
        del availability[_MCP]
        db.execute(settings.update().where(settings.c.user_id.is_(None), settings.c.key == 'integrations').values(data=doc))


def downgrade() -> None:
    db = op.get_bind()
    documents = _documents(db)
    rights = []
    changed = set()
    for group_id, permissions in db.execute(sa.select(groups)):
        if group_id != 'admin':
            rights.append(permissions.copy())
        permissions.pop('sessionTemplates', None)
        db.execute(groups.update().where(groups.c.id == group_id).values(permissions=permissions))
    for flag, (key, field, default) in _GATES.items():
        # Older releases cannot restrict templates per group. Fail closed on mixed permissions.
        enabled = (all if flag == 'sessionTemplates' else any)(p.get(flag) is True for p in rights)
        if enabled != default:
            documents.setdefault(key, {})[field] = enabled
            changed.add(key)
    if any(p.get('personalMcp') for p in rights):
        documents.setdefault('integrations', {}).setdefault('adapter_availability', {}).setdefault(_MCP, 'full')
        changed.add('integrations')
    for key in changed:
        doc = documents[key]
        result = db.execute(settings.update().where(settings.c.user_id.is_(None), settings.c.key == key).values(data=doc))
        if not result.rowcount:
            db.execute(settings.insert().values(id=uuid4(), key=key, data=doc))
