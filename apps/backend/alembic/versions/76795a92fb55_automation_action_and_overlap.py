"""automation action and overlap

Revision ID: 76795a92fb55
Revises: 6eed6b9010da
Create Date: 2026-12-26 11:47:23.805275
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '76795a92fb55'
down_revision: Union[str, None] = '6eed6b9010da'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('automations', sa.Column('action', sa.String(length=10), server_default='agent', nullable=False))
    op.add_column('automations', sa.Column('overlap', sa.String(length=10), server_default='skip', nullable=False))
    op.create_check_constraint(op.f('ck_automations_action_valid'), 'automations', "action IN ('agent', 'notify')")
    op.create_check_constraint(op.f('ck_automations_overlap_valid'), 'automations', "overlap IN ('skip', 'queue', 'merge')")


def downgrade() -> None:
    # Never turn reminder text into an executable agent task on downgrade.
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM automations WHERE action <> 'agent' OR overlap <> 'skip')")):
        raise RuntimeError("Reset automation actions and overlap policies before downgrading")
    op.drop_constraint(op.f('ck_automations_overlap_valid'), 'automations', type_='check')
    op.drop_constraint(op.f('ck_automations_action_valid'), 'automations', type_='check')
    op.drop_column('automations', 'overlap')
    op.drop_column('automations', 'action')
