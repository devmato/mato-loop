"""automation webhook trigger

Revision ID: 4f2842eb34b1
Revises: 0975eb3f00ce
Create Date: 2026-12-14 21:09:27.583978
"""

from typing import Sequence, Union

from alembic import op


revision: str = '4f2842eb34b1'
down_revision: Union[str, None] = '0975eb3f00ce'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Alembic does not detect changes to existing CHECK constraints.
    op.drop_constraint(op.f('ck_automation_runs_trigger_valid'), 'automation_runs', type_='check')
    op.create_check_constraint(
        op.f('ck_automation_runs_trigger_valid'), 'automation_runs',
        "trigger IN ('scheduled', 'manual', 'agent_response', 'agent_error', 'webhook')",
    )


def downgrade() -> None:
    # Keep run history without letting a queued webhook run as a manual request.
    op.execute("UPDATE automation_runs SET status = 'cancelled', completed_at = now() "
               "WHERE trigger = 'webhook' AND status = 'queued'")
    op.execute("UPDATE automation_runs SET trigger = 'manual' WHERE trigger = 'webhook'")
    op.drop_constraint(op.f('ck_automation_runs_trigger_valid'), 'automation_runs', type_='check')
    op.create_check_constraint(
        op.f('ck_automation_runs_trigger_valid'), 'automation_runs',
        "trigger IN ('scheduled', 'manual', 'agent_response', 'agent_error')",
    )
