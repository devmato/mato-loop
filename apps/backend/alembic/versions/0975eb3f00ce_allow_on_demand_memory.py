"""allow on demand memory

Revision ID: 0975eb3f00ce
Revises: 148876adaf85
Create Date: 2026-12-11 23:38:05.334408
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB


revision: str = '0975eb3f00ce'
down_revision: str | None = '148876adaf85'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CODING_ID = "00000000-0000-4000-8000-000000000102"
CONSTRAINT = "ck_chat_sessions_memory_mode_valid"


def _replace_template_mode(old: str, new: str, *, fresh_install: bool = False) -> None:
    connection = op.get_bind()
    settings = sa.table("settings", sa.column("id", sa.Uuid()), sa.column("key"),
                        sa.column("user_id"), sa.column("data", JSONB()))
    query = sa.select(settings.c.id, settings.c.data).where(settings.c.key == "session-templates")
    if fresh_install:
        # Older revisions seed the instance template before any accounts exist.
        query = query.where(settings.c.user_id.is_(None), ~sa.select(1).select_from(sa.table("user_accounts")).exists())
    for row in connection.execute(query).mappings():
        data = row["data"]
        changed = False
        for template in data.get("templates", []):
            if fresh_install and template.get("id") != CODING_ID:
                continue
            for key in ("memory_mode", "memoryMode"):
                if template.get(key) == old:
                    template[key] = new
                    changed = True
        if changed:
            connection.execute(settings.update().where(settings.c.id == row["id"]).values(data=data))


def _set_constraint(condition: str) -> None:
    op.drop_constraint(op.f(CONSTRAINT), "chat_sessions", type_="check")
    op.create_check_constraint(op.f(CONSTRAINT), "chat_sessions", condition)


def upgrade() -> None:
    _set_constraint("memory_mode IN ('full', 'read_only', 'on_demand', 'disabled')")
    _replace_template_mode("read_only", "on_demand", fresh_install=True)


def downgrade() -> None:
    # Older versions cannot retain explicit Memory access without automatic retrieval.
    op.execute("UPDATE chat_sessions SET memory_mode = 'disabled' WHERE memory_mode = 'on_demand'")
    _replace_template_mode("on_demand", "disabled")
    _set_constraint("memory_mode IN ('full', 'read_only', 'disabled')")
