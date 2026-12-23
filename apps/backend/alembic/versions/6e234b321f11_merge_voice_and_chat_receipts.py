"""merge voice and chat receipts

Revision ID: 6e234b321f11
Revises: 8618050cf81f, 1f5af26a8d74
Create Date: 2026-12-23 21:51:27.050755
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '6e234b321f11'
down_revision: Union[str, None] = ('8618050cf81f', '1f5af26a8d74')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
