"""checkpoint dependencies

Revision ID: 6eed6b9010da
Revises: 89bf8b96b7c1
Create Date: 2026-12-24 16:29:48.530696
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '6eed6b9010da'
down_revision: Union[str, None] = '89bf8b96b7c1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('context_summaries', sa.Column('history_dependencies', postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True))
    # Writers may run concurrently. Only the optional index builder needs an
    # exclusive lock, and never waits for it. No trigger reads transcript text.
    op.execute("""
        CREATE FUNCTION invalidate_history_dependencies(sid uuid, changed_at timestamptz, mid uuid)
        RETURNS void LANGUAGE plpgsql AS $$
        BEGIN
            PERFORM pg_advisory_xact_lock_shared(hashtextextended('history:' || sid::text, 0));
            UPDATE context_summaries AS s SET history_dependencies = NULL
            FROM messages AS boundary
            WHERE s.session_id = sid AND s.history_dependencies IS NOT NULL
              AND boundary.id = s.covered_through_message_id
              AND (changed_at, mid) <= (boundary.created_at, boundary.id);
        END $$
    """)
    op.execute("""
        CREATE FUNCTION invalidate_message_history() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                PERFORM invalidate_history_dependencies(OLD.session_id, OLD.created_at, OLD.id);
            END IF;
            IF TG_OP = 'INSERT' OR (TG_OP = 'UPDATE' AND
                (OLD.session_id, OLD.created_at, OLD.id) IS DISTINCT FROM (NEW.session_id, NEW.created_at, NEW.id)) THEN
                PERFORM invalidate_history_dependencies(NEW.session_id, NEW.created_at, NEW.id);
            END IF;
            RETURN NULL;
        END $$
    """)
    op.execute("""
        CREATE FUNCTION invalidate_attachment_history() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                PERFORM invalidate_history_dependencies(session_id, created_at, id) FROM messages WHERE id = OLD.message_id;
            END IF;
            IF TG_OP = 'INSERT' OR (TG_OP = 'UPDATE' AND OLD.message_id <> NEW.message_id) THEN
                PERFORM invalidate_history_dependencies(session_id, created_at, id) FROM messages WHERE id = NEW.message_id;
            END IF;
            RETURN NULL;
        END $$
    """)
    op.execute("""CREATE TRIGGER invalidate_message_history AFTER INSERT OR UPDATE OR DELETE
                  ON messages FOR EACH ROW EXECUTE FUNCTION invalidate_message_history()""")
    op.execute("""CREATE TRIGGER invalidate_attachment_history AFTER INSERT OR UPDATE OR DELETE
                  ON message_attachments FOR EACH ROW EXECUTE FUNCTION invalidate_attachment_history()""")


def downgrade() -> None:
    op.execute('DROP TRIGGER invalidate_attachment_history ON message_attachments')
    op.execute('DROP TRIGGER invalidate_message_history ON messages')
    op.execute('DROP FUNCTION invalidate_attachment_history()')
    op.execute('DROP FUNCTION invalidate_message_history()')
    op.execute('DROP FUNCTION invalidate_history_dependencies(uuid, timestamptz, uuid)')
    op.drop_column('context_summaries', 'history_dependencies')
