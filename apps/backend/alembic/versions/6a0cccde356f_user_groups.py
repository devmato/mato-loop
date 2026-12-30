"""user groups

Revision ID: 6a0cccde356f
Revises: d5ee551d608f
Create Date: 2026-12-29 20:30:31.226724
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '6a0cccde356f'
down_revision: Union[str, None] = 'd5ee551d608f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table('group_changes',
    sa.Column('id', sa.Uuid(), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('actor_id', sa.Uuid(), nullable=False),
    sa.Column('group_id', sa.String(length=36), nullable=False),
    sa.Column('user_id', sa.Uuid(), nullable=True),
    sa.Column('changes', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_group_changes'))
    )
    op.create_table('user_groups',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('name', sa.String(length=80), nullable=False),
    sa.Column('permissions', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_user_groups'))
    )
    op.create_index('uq_user_groups_name_ci', 'user_groups', [sa.literal_column('lower(name)')], unique=True)
    full = dict.fromkeys((
        'personalComputers', 'integratedComputer', 'personalProviders', 'modelDefaults',
        'personalProfiles', 'personas', 'skills', 'toolRules', 'web', 'personalIntegrations',
        'personalMcp', 'automations', 'projects', 'memory', 'variables',
    ), True) | {'providers': None, 'profiles': None, 'integrations': None}
    existing = op.get_bind().scalar(sa.text('SELECT EXISTS (SELECT FROM user_accounts)'))
    initial = full if existing else {
        **dict.fromkeys(full, False), 'providers': None, 'profiles': None,
        'integrations': [], 'projects': True, 'memory': True, 'personas': True,
    }
    groups = sa.table('user_groups', sa.column('id', sa.String), sa.column('name', sa.String),
                      sa.column('permissions', postgresql.JSONB))
    op.bulk_insert(groups, [
        {'id': 'admin', 'name': 'Admin', 'permissions': full},
        {'id': 'user', 'name': 'User', 'permissions': initial},
    ])
    op.add_column('user_accounts', sa.Column('group_id', sa.String(length=36), server_default='user', nullable=False))
    op.execute("UPDATE user_accounts SET group_id = 'admin' WHERE is_admin")
    op.create_index(op.f('ix_user_accounts_group_id'), 'user_accounts', ['group_id'], unique=False)
    op.create_foreign_key(op.f('fk_user_accounts_group_id_user_groups'), 'user_accounts', 'user_groups', ['group_id'], ['id'])
    op.drop_column('user_accounts', 'is_admin')


def downgrade() -> None:
    op.add_column('user_accounts', sa.Column('is_admin', sa.BOOLEAN(), server_default=sa.text('false'), autoincrement=False, nullable=False))
    op.execute("UPDATE user_accounts SET is_admin = true WHERE group_id = 'admin'")
    op.drop_constraint(op.f('fk_user_accounts_group_id_user_groups'), 'user_accounts', type_='foreignkey')
    op.drop_index(op.f('ix_user_accounts_group_id'), table_name='user_accounts')
    op.drop_column('user_accounts', 'group_id')
    op.drop_index('uq_user_groups_name_ci', table_name='user_groups')
    op.drop_table('user_groups')
    op.drop_table('group_changes')
