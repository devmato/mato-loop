"""Normalize chat receipts

Revision ID: 8618050cf81f
Revises: 0c0cc1df3a48
Create Date: 2026-12-23 19:35:27.936663
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '8618050cf81f'
down_revision: Union[str, None] = '0c0cc1df3a48'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Bind by run input, never temporal proximity. Retries and tool rounds must agree.
    op.execute(sa.text("""
        WITH pages AS (
            SELECT r.session_id, r.input_message_id,
                   a.provider_data #> '{_matoloop,memoryOverview}' AS page
            FROM messages a JOIN agent_runs r ON r.session_id = a.session_id
                AND r.id::text = a.provider_data #>> '{_matoloop,runId}'
            WHERE a.role = 'assistant' AND a.error_code IS NULL
              AND a.provider_data #> '{_matoloop,memoryOverview}' IS NOT NULL
        ), agreed AS (
            SELECT session_id, input_message_id, any_value(page) AS page
            FROM pages GROUP BY session_id, input_message_id HAVING count(DISTINCT page) = 1
        )
        UPDATE messages u SET provider_data = jsonb_set(
            u.provider_data, '{_matoloop,memoryContext,overview}', agreed.page)
        FROM agreed
        WHERE u.id = agreed.input_message_id AND u.session_id = agreed.session_id
          AND u.role = 'user' AND u.error_code IS NULL
          AND u.provider_data #>> '{_matoloop,memoryContext,overview}' IS NULL
          AND jsonb_typeof(u.provider_data #> '{_matoloop,memoryContext,content}') = 'string'
          AND u.provider_data #>> '{_matoloop,memoryContext,content}' LIKE '%"memoryOverview":%'
          AND (page = '{"hasMore": false, "nextCursor": null}'::jsonb OR (
              page = jsonb_build_object('hasMore', true, 'nextCursor', jsonb_build_object(
                  'id', page #>> '{nextCursor,id}', 'updatedAt', page #>> '{nextCursor,updatedAt}'))
              AND pg_input_is_valid(page #>> '{nextCursor,id}', 'uuid')
              AND page #>> '{nextCursor,updatedAt}' ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T'
              AND pg_input_is_valid(page #>> '{nextCursor,updatedAt}', 'timestamptz')
          ))
    """))

    # Keep both guards and the historical evidence. A mutable session copy cannot
    # establish the provenance of a direct package read, even with a file digest.
    op.execute(sa.text("""
        UPDATE messages SET provider_data = jsonb_set(
            provider_data, '{_matoloop,skillLoad,inactive}', 'true'::jsonb)
        WHERE role = 'tool' AND provider_data #>> '{_matoloop,toolName}' = 'load_skill'
          AND jsonb_typeof(provider_data #> '{_matoloop,skillLoad}') = 'object'
          AND CASE WHEN pg_input_is_valid(content, 'jsonb')
                   THEN content::jsonb ? 'filesBasePath' ELSE false END
    """))
    op.execute(sa.text("""
        UPDATE messages SET provider_data = jsonb_set(
            provider_data, '{_matoloop,skillReferenceRead,inactive}', 'true'::jsonb)
        WHERE role = 'tool' AND provider_data #>> '{_matoloop,toolName}' = 'read'
          AND jsonb_typeof(provider_data #> '{_matoloop,skillReferenceRead}') = 'object'
    """))

    # Archive only unidentified MCP bindings, not the other tools in a mixed search.
    op.execute(sa.text("""
        WITH searches AS (
            SELECT id, provider_data #> '{_matoloop,toolDiscovery}' AS discovery
            FROM messages WHERE role = 'tool' AND provider_data #>> '{_matoloop,toolName}' = 'search_tools'
        ), inactive AS (
            SELECT id, array_agg(name) AS names, jsonb_object_agg(name, ids) AS bindings
            FROM searches, jsonb_each(CASE WHEN jsonb_typeof(discovery->'tools') = 'object'
                                          THEN discovery->'tools' END) AS entry(name, ids)
            WHERE left(name, 4) = 'mcp_' AND NOT (discovery ? 'inactiveTools')
              AND (jsonb_typeof(discovery->'catalogNames'->name) IS DISTINCT FROM 'string'
                   OR discovery->'catalogNames'->>name = '')
            GROUP BY id
        )
        UPDATE messages m SET provider_data = jsonb_set(
            m.provider_data, '{_matoloop,toolDiscovery}',
            (m.provider_data #> '{_matoloop,toolDiscovery}') || jsonb_build_object(
                'tools', (m.provider_data #> '{_matoloop,toolDiscovery,tools}') - inactive.names,
                'inactiveTools', inactive.bindings))
        FROM inactive WHERE m.id = inactive.id
    """))


def downgrade() -> None:
    # No schema change. Never erase a saved cursor or restore unverified bindings.
    pass
