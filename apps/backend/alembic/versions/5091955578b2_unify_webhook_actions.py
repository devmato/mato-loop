"""unify webhook actions

Revision ID: 5091955578b2
Revises: 76795a92fb55
Create Date: 2026-12-26 12:08:46.326540
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '5091955578b2'
down_revision: Union[str, None] = '76795a92fb55'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Keep manual/scheduled work and existing links on the original. A different
    # webhook action needs its own definition, never a copy of the schedules.
    op.execute("""
        WITH split AS (
            SELECT c.id AS hook, gen_random_uuid() AS target, c.metadata->>'action' AS kind, a.*
            FROM credentials c JOIN automations a ON c.label = a.id::text AND c.user_id = a.user_id
            WHERE c.kind = 'automation.webhook' AND c.metadata->>'action' <> a.action
        ), created AS (
            INSERT INTO automations (id, user_id, execution_session_id, name, task, enabled, action,
                                     model_id, model_reselection_required, notification_mode, overlap)
            SELECT target, user_id, execution_session_id, name,
                   CASE WHEN kind = 'notify' THEN 'Webhook empfangen.' ELSE task END, enabled, kind,
                   CASE WHEN kind = 'agent' THEN model_id END,
                   kind = 'agent' AND model_reselection_required, notification_mode, overlap
            FROM split RETURNING id
        )
        UPDATE credentials c SET label = s.target::text,
            metadata = c.metadata || jsonb_build_object('deliveryScope', c.label), updated_at = now()
        FROM split s JOIN created ON created.id = s.target WHERE c.id = s.hook
    """)
    op.execute("UPDATE credentials SET metadata = metadata - 'action' WHERE kind = 'automation.webhook'")


def downgrade() -> None:
    # Do not recombine definitions that may have been edited independently.
    op.execute("""
        UPDATE credentials c SET metadata = c.metadata || jsonb_build_object('action', a.action)
        FROM automations a WHERE c.kind = 'automation.webhook' AND c.label = a.id::text AND c.user_id = a.user_id
    """)
