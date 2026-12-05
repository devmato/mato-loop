"""track diagnostic payload size

Revision ID: 8cac01129b7b
Revises: 5c4f8dee8b2b
Create Date: 2026-12-03 20:26:30.005110
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '8cac01129b7b'
down_revision: Union[str, None] = '5c4f8dee8b2b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('diagnostic_events', sa.Column('payload_bytes', sa.BigInteger(), nullable=True))
    op.execute('UPDATE diagnostic_events SET payload_bytes = octet_length(payload::text)')
    op.alter_column('diagnostic_events', 'payload_bytes', nullable=False)


def downgrade() -> None:
    op.drop_column('diagnostic_events', 'payload_bytes')
