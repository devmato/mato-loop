"""merge native push and webhooks

Revision ID: 34958734e839
Revises: 4f2842eb34b1, a612889c58f4
Create Date: 2026-12-15 20:32:30.602138
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '34958734e839'
down_revision: Union[str, None] = ('4f2842eb34b1', 'a612889c58f4')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
