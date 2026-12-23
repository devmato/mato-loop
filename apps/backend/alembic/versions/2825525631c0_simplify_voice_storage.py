"""remove unused voice item and duplicate session link

Revision ID: 2825525631c0
Revises: 0c0cc1df3a48
Create Date: 2026-12-19 20:44:54.986226
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '2825525631c0'
down_revision: Union[str, None] = '0c0cc1df3a48'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Keep both preconditions true until the transactional DDL completes.
    op.execute('LOCK TABLE voice_items, voice_delegations IN ACCESS EXCLUSIVE MODE')
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT FROM voice_items) THEN
                RAISE EXCEPTION 'Cannot remove nonempty voice_items. Review legacy voice records before upgrading.';
            END IF;
            IF EXISTS (SELECT FROM voice_delegations WHERE work_session_id IS DISTINCT FROM source_session_id) THEN
                RAISE EXCEPTION 'Cannot merge distinct voice session links. Review legacy delegations before upgrading.';
            END IF;
        END $$
    """)
    op.drop_table('voice_items')
    op.drop_constraint(op.f('fk_voice_delegations_work_session_id_chat_sessions'), 'voice_delegations', type_='foreignkey')
    op.drop_column('voice_delegations', 'work_session_id')


def downgrade() -> None:
    op.add_column('voice_delegations', sa.Column('work_session_id', sa.UUID(), autoincrement=False, nullable=True))
    op.execute('UPDATE voice_delegations SET work_session_id = source_session_id')
    op.create_foreign_key(op.f('fk_voice_delegations_work_session_id_chat_sessions'), 'voice_delegations', 'chat_sessions', ['work_session_id'], ['id'], ondelete='SET NULL')
    op.create_table('voice_items',
    sa.Column('id', sa.UUID(), autoincrement=False, nullable=False),
    sa.Column('connection_id', sa.UUID(), autoincrement=False, nullable=False),
    sa.Column('provider_item_id', sa.VARCHAR(length=210), autoincrement=False, nullable=False),
    sa.Column('message_id', sa.UUID(), autoincrement=False, nullable=False),
    sa.Column('final', sa.BOOLEAN(), autoincrement=False, nullable=False),
    sa.Column('interrupted', sa.BOOLEAN(), autoincrement=False, nullable=False),
    sa.Column('audio_end_ms', sa.INTEGER(), autoincrement=False, nullable=True),
    sa.ForeignKeyConstraint(['connection_id'], ['voice_connections.id'], name=op.f('fk_voice_items_connection_id_voice_connections'), ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['message_id'], ['messages.id'], name=op.f('fk_voice_items_message_id_messages'), ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id', name=op.f('pk_voice_items')),
    sa.UniqueConstraint('connection_id', 'provider_item_id', name=op.f('uq_voice_items_connection_id'), postgresql_include=[], postgresql_nulls_not_distinct=False),
    sa.UniqueConstraint('message_id', name=op.f('uq_voice_items_message_id'), postgresql_include=[], postgresql_nulls_not_distinct=False)
    )
