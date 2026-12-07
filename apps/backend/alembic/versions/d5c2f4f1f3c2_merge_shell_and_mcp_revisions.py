"""merge shell and mcp revisions

Revision ID: d5c2f4f1f3c2
Revises: 161f8899125a, ca55252ae19e
Create Date: 2026-12-07 18:28:57.130529
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd5c2f4f1f3c2'
down_revision: Union[str, None] = ('161f8899125a', 'ca55252ae19e')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
