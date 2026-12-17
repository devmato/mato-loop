"""add ephemeral sessions

Revision ID: 0c0cc1df3a48
Revises: 88429b5407e7
Create Date: 2026-12-16 23:40:11.607390
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0c0cc1df3a48"
down_revision: str | None = "88429b5407e7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint(op.f('ck_chat_sessions_session_type_valid'), 'chat_sessions', type_='check')
    op.create_check_constraint(
        op.f('ck_chat_sessions_session_type_valid'), 'chat_sessions',
        "session_type IN ('chat', 'automation', 'ephemeral')",
    )


def downgrade() -> None:
    op.execute("DELETE FROM chat_sessions WHERE session_type = 'ephemeral'")
    op.drop_constraint(op.f('ck_chat_sessions_session_type_valid'), 'chat_sessions', type_='check')
    op.create_check_constraint(
        op.f('ck_chat_sessions_session_type_valid'), 'chat_sessions',
        "session_type IN ('chat', 'automation')",
    )
