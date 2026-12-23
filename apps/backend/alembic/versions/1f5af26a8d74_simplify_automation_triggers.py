"""simplify automation triggers

Revision ID: 1f5af26a8d74
Revises: 2825525631c0
Create Date: 2026-12-21 09:23:50.607746
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '1f5af26a8d74'
down_revision: Union[str, None] = '2825525631c0'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('automations', sa.Column('notification_mode', sa.String(length=20), server_default='agent', nullable=False))
    op.create_check_constraint(
        op.f('ck_automations_notification_mode_valid'), 'automations',
        "notification_mode IN ('always', 'agent', 'errors_only')",
    )
    # Keep historical triggers and their source references. Do not execute pending
    # events as manual jobs or disable unrelated schedules and webhook bindings.
    op.execute("UPDATE automation_runs SET status = 'cancelled', completed_at = now() "
               "WHERE trigger IN ('agent_response', 'agent_error') AND status = 'queued'")
    op.execute("UPDATE automations SET revision = revision + 1, updated_at = now() "
               "WHERE triggers <> '[]'::jsonb")
    op.drop_column('automations', 'triggers')


def downgrade() -> None:
    # Never infer subscriptions from history or silently discard user preferences.
    op.add_column('automations', sa.Column('triggers', postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False))
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM automations WHERE notification_mode <> 'agent')")):
        raise RuntimeError("Reset automation notification modes to agent before downgrading")
    op.drop_constraint(op.f('ck_automations_notification_mode_valid'), 'automations', type_='check')
    op.drop_column('automations', 'notification_mode')
