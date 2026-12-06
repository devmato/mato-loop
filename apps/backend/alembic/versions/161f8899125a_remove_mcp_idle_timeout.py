"""remove MCP idle timeout

Revision ID: 161f8899125a
Revises: 8cac01129b7b
Create Date: 2026-12-06 20:29:01.989711
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '161f8899125a'
down_revision: Union[str, None] = '8cac01129b7b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(sa.text("""
        UPDATE settings
        SET data = jsonb_set(data, '{instances}', (
            SELECT jsonb_agg(
                CASE WHEN item->>'adapter_type' = 'mcp_stdio'
                          AND jsonb_typeof(item->'config') = 'object'
                    THEN jsonb_set(item, '{config}',
                        (item->'config') - ARRAY['idleTimeoutSeconds', 'idle_timeout_seconds'])
                    ELSE item END
                ORDER BY position
            )
            FROM jsonb_array_elements(data->'instances') WITH ORDINALITY AS entries(item, position)
        ))
        WHERE key = 'integrations' AND data @> '{"instances":[{"adapter_type":"mcp_stdio"}]}'
    """))


def downgrade() -> None:
    # Older versions fall back to their default timeout.
    pass
