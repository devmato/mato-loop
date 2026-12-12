from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.agent.context import _model_order
from mato_loop_backend.agent.interaction_context import is_current_user_record
from mato_loop_backend.agent.projection import CHECKPOINT_HEADER, checkpoint_header
from mato_loop_backend.agent.run_support import (
    AUTOMATIC_EPISODE_EXCERPT_MAX_CHARACTERS,
    AUTOMATIC_EPISODE_MAX_DISTANCE,
    MEMORY_OVERVIEW_MAX_ITEMS,
)
from mato_loop_backend.agent.runtime_memory import (
    _automatic_context_character_budget,
    _bounded_automatic_payload,
    _bounded_memory_overview,
    _cross_session_context_text,
    _current_memory_query,
    _durable_memory_payload,
    _memory_overview_continuation,
    _memory_overview_requested,
    _memory_rag_query,
    _mentioned_memory_names,
    _recent_episode_overview_requested,
    _session_bootstrap_requested,
)
from mato_loop_backend.memory import policy as memory_policy
from mato_loop_backend.memory.embeddings import EmbeddingError, embedding_client
from mato_loop_backend.memory.episode_retrieval import (
    EpisodeReference,
    EpisodeRetrievalService,
)
from mato_loop_backend.memory.retrieval import (
    MemoryRetrievalService,
    MemoryRetrieveMode,
)
from mato_loop_backend.memory.service import MemoryScope, MemoryService
from mato_loop_backend.models import ChatSession, ContextSummary, Message
from mato_loop_backend.settings import AgentRuntimeSettings, MemorySettings
from mato_loop_backend.settings.models import ModelConfig, TrustLevel


class MemoryContextSnapshot(BaseModel):
    content: str | None
    memory_count: int = 0
    episode_count: int = 0
    overview: dict[str, Any] | None = None


def _saved_memory_context(record: Message) -> MemoryContextSnapshot | None:
    try:
        value = (record.provider_data or {}).get("_matoloop", {}).get("memoryContext")
        return MemoryContextSnapshot.model_validate(value) if value is not None else None
    except ValidationError:
        return None


async def _historical_memory_contexts(
    db: AsyncSession, session: ChatSession, records: list[Message], current_index: int,
) -> dict[UUID, str]:
    if not any(index != current_index and item.role == "user" for index, item in enumerate(records)):
        return {}
    checkpoint = await db.scalar(
        select(ContextSummary)
        .where(ContextSummary.session_id == session.id, ContextSummary.content.startswith(CHECKPOINT_HEADER))
        .order_by(ContextSummary.created_at.desc(), ContextSummary.id.desc()).limit(1)
    )
    covered_id = checkpoint.covered_through_message_id if checkpoint is not None else None
    boundary = next((index + 1 for index, item in enumerate(records) if item.id == covered_id), 0)
    anchor_id = checkpoint_header(checkpoint.content).get("anchorMessageId") if boundary else None
    return {
        item.id: snapshot.content for index, item in enumerate(records)
        if index != current_index and item.role == "user" and (index >= boundary or (anchor_id and str(item.id) == anchor_id))
        and (snapshot := _saved_memory_context(item)) is not None and snapshot.content is not None
    }


def _saved_overview_state(records: list[Message]) -> dict[str, Any] | None:
    # Older snapshots only recorded the cursor on the assistant message.
    for item in reversed(records):
        if item.role == "assistant":
            state = (item.provider_data or {}).get("_matoloop", {}).get("memoryOverview")
            if isinstance(state, dict):
                return state
    return None


@dataclass
class MemoryTurn:
    candidates: list[tuple[str | None, int, int]]
    historical_contexts: dict[UUID, str] = field(default_factory=dict)
    scope: MemoryScope | None = None
    overview_prefetched: bool = False
    overview_has_more: bool = False
    overview_runtime_state: dict[str, Any] | None = None
    current_snapshot: MemoryContextSnapshot | None = None


async def prepare_memory_context(
    db: AsyncSession,
    session: ChatSession,
    records: list[Message],
    *,
    model: ModelConfig,
    trust_level: TrustLevel,
    memory_state: memory_policy.EffectiveMemory,
    settings: MemorySettings,
    runtime_settings: AgentRuntimeSettings,
    excluded_content_hashes: frozenset[str],
    embedding_enabled: Callable[[], bool],
    known_names: tuple[str, ...] = (),
    timings: dict[str, int] | None = None,
) -> MemoryTurn:
    def mark(key: str, started: float) -> None:
        if timings is not None:
            timings[key] = round((time.monotonic() - started) * 1000)

    started = time.monotonic()
    ordered = _model_order([item for item in records if item.error_code is None])
    current_index = next((i for i in range(len(ordered) - 1, -1, -1) if is_current_user_record(ordered[i])), len(ordered))
    turn = MemoryTurn(candidates=[], historical_contexts=await _historical_memory_contexts(db, session, ordered, current_index))
    mark("memoryHistoryReplayMs", started)
    if current_index < len(ordered) and (snapshot := _saved_memory_context(ordered[current_index])) is not None:
        turn.current_snapshot = snapshot
        turn.candidates.append((None, snapshot.memory_count, snapshot.episode_count))
        turn.overview_runtime_state = snapshot.overview
        if snapshot.overview is None and snapshot.content and '"memoryOverview":' in snapshot.content:
            turn.overview_runtime_state = _saved_overview_state(ordered[current_index + 1:])
        turn.overview_prefetched = turn.overview_runtime_state is not None
        turn.overview_has_more = bool((turn.overview_runtime_state or {}).get("hasMore"))
        return turn
    if memory_state.read_enabled:
        turn.scope = await MemoryService.scope(
            db, owner_id=session.user_id, readable_by=trust_level,
            excluded_content_hashes=excluded_content_hashes,
        )
        started = time.monotonic()
        pinned_memories = await MemoryService.pinned_context(
            db, owner_id=session.user_id, input_trust_level=trust_level,
            excluded_content_hashes=excluded_content_hashes,
        )
        mark("memoryPinsMs", started)
        project_sessions = None
        has_more_project_sessions = False
        if session.project_id is not None:
            started = time.monotonic()
            index = await EpisodeRetrievalService.project_index(
                db, owner_id=session.user_id, current_session_id=session.id,
                project_id=session.project_id,
                readable_by=trust_level,
            )
            mark("memoryProjectIndexMs", started)
            project_sessions = index.items
            has_more_project_sessions = index.has_more
        budget = _automatic_context_character_budget(model, runtime_settings, settings)
        _, _, bounded_project_index = _bounded_automatic_payload(
            [], [], [], max_characters=budget,
            project_sessions=project_sessions,
            has_more_project_sessions=has_more_project_sessions,
        )
        started = time.monotonic()
        if memory_state.on_demand:
            pinned_references = [("pinned", item) for item in pinned_memories]
            turn.candidates.append((
                _cross_session_context_text(pinned_references, [], project_session_index=bounded_project_index),
                len(pinned_references), 0,
            ))
            if bounded_project_index is not None:
                turn.candidates.append((
                    _cross_session_context_text(pinned_references, []), len(pinned_references), 0,
                ))
        elif _memory_overview_requested(records):
            continuation = _memory_overview_continuation(records)
            should_retrieve = continuation is None or bool(continuation.get("hasMore"))
            cursor_updated_at = None
            cursor_id = None
            if continuation is not None and should_retrieve:
                cursor = continuation.get("nextCursor")
                if isinstance(cursor, dict):
                    try:
                        cursor_updated_at = datetime.fromisoformat(str(cursor["updatedAt"]))
                        cursor_id = UUID(str(cursor["id"]))
                    except (KeyError, TypeError, ValueError):
                        cursor_updated_at = None
                        cursor_id = None
            items = []
            retrieval_has_more = False
            if should_retrieve:
                overview_result = await MemoryRetrievalService.retrieve(
                    db, owner_id=session.user_id, mode=MemoryRetrieveMode.BROWSE,
                    query=None, readable_by=trust_level,
                    cursor_updated_at=cursor_updated_at, cursor_id=cursor_id,
                    limit=MEMORY_OVERVIEW_MAX_ITEMS,
                    excluded_content_hashes=excluded_content_hashes,
                )
                items = overview_result.items
                retrieval_has_more = overview_result.has_more
            overview_payload, last_item, omitted_items = _bounded_memory_overview(items)
            pinned_ids = {item.id for item in pinned_memories}
            overview_payload = [
                item for item in overview_payload if UUID(item["id"]) not in pinned_ids
            ]
            pinned_references = [("pinned", item) for item in pinned_memories]
            overview_context = {
                "durableMemories": _durable_memory_payload(pinned_references),
                "memoryOverview": overview_payload,
                "priorSessionEpisodes": [],
            }
            if bounded_project_index is not None:
                overview_context["projectSessionIndex"] = bounded_project_index
            memory_text = json.dumps(overview_context, ensure_ascii=False)
            turn.overview_has_more = bool(
                last_item is not None and (retrieval_has_more or omitted_items)
            )
            next_cursor = (
                {"updatedAt": last_item.updated_at.isoformat(), "id": str(last_item.id)}
                if turn.overview_has_more and last_item is not None else None
            )
            turn.overview_runtime_state = {
                "hasMore": turn.overview_has_more, "nextCursor": next_cursor,
            }
            turn.overview_prefetched = True
            turn.candidates.append((memory_text, len(pinned_memories) + len(overview_payload), 0))
        else:
            automatic_memories = []
            relevant_episodes: list[EpisodeReference] = []
            recent_episodes: list[EpisodeReference] = []
            rag_query = _memory_rag_query(records)
            names = _mentioned_memory_names(records, known_names) if rag_query else ()
            semantic_enabled = embedding_enabled()
            query_embedding = None
            if rag_query and semantic_enabled and (
                settings.automatic_memory_snippet_limit > 0 or settings.automatic_session_snippet_limit > 0
            ):
                # Preserve the loaded run state without holding a connection across the embedding call.
                await db.commit()
                embedding_started = time.monotonic()
                try:
                    query_embedding = await embedding_client.embed_query(rag_query)
                except EmbeddingError:
                    semantic_enabled = False
                finally:
                    mark("memoryEmbeddingMs", embedding_started)
            if rag_query and settings.automatic_memory_snippet_limit > 0:
                search_started = time.monotonic()
                automatic_memories = (
                    await MemoryRetrievalService.retrieve(
                        db, owner_id=session.user_id, mode=MemoryRetrieveMode.SEARCH,
                        query=rag_query, readable_by=trust_level, pinned=False,
                        limit=settings.automatic_memory_snippet_limit,
                        query_embedding=query_embedding, semantic_enabled=semantic_enabled,
                        max_semantic_distance=AUTOMATIC_EPISODE_MAX_DISTANCE,
                        excluded_content_hashes=excluded_content_hashes,
                        exact_names=names,
                    )
                ).items
                mark("memorySearchMs", search_started)
            if rag_query and settings.automatic_session_snippet_limit > 0:
                search_started = time.monotonic()
                relevant_episodes = (
                    await EpisodeRetrievalService.retrieve(
                        db, owner_id=session.user_id, current_session_id=session.id,
                        readable_by=trust_level, query=rag_query,
                        limit=(settings.automatic_session_snippet_limit if session.project_id is not None
                               else min(1, settings.automatic_session_snippet_limit)),
                        query_embedding=query_embedding, semantic_enabled=semantic_enabled,
                        max_semantic_distance=AUTOMATIC_EPISODE_MAX_DISTANCE,
                        anchor_only=True, full_sessions_only=True,
                        project_id=session.project_id,
                        exact_names=names,
                        current_query=_current_memory_query(records),
                        include_summaries=settings.session_summaries_enabled,
                    )
                ).references
                mark("memoryEpisodeSearchMs", search_started)
            if rag_query and settings.recent_session_snippet_limit > 0 and (
                _session_bootstrap_requested(records) or _recent_episode_overview_requested(records)
            ):
                recent_started = time.monotonic()
                recent_episodes = (
                    await EpisodeRetrievalService.recent(
                        db, owner_id=session.user_id, current_session_id=session.id,
                        readable_by=trust_level, limit=settings.recent_session_snippet_limit,
                        excerpt_messages=4, max_excerpt_characters=AUTOMATIC_EPISODE_EXCERPT_MAX_CHARACTERS,
                        full_sessions_only=True,
                        project_id=session.project_id,
                    )
                ).references
                mark("memoryRecentEpisodesMs", recent_started)
            pinned_ids = {item.id for item in pinned_memories}
            summaries = {}
            if settings.session_summaries_enabled:
                from mato_loop_backend.memory.session_summaries import selected_summaries

                summaries_started = time.monotonic()
                summaries = await selected_summaries(
                    db, [*relevant_episodes, *recent_episodes],
                    owner_id=session.user_id, current_session_id=session.id,
                    project_id=session.project_id, trust=trust_level,
                )
                mark("memorySummariesMs", summaries_started)
            automatic_payload, episode_payload, bounded_project_index = _bounded_automatic_payload(
                [item for item in automatic_memories if item.id not in pinned_ids], relevant_episodes, recent_episodes,
                max_characters=budget, project_session=session.project_id is not None,
                project_sessions=project_sessions, has_more_project_sessions=has_more_project_sessions,
                session_summaries=summaries,
            )
            pinned_references = [("pinned", item) for item in pinned_memories]
            memory_text = _cross_session_context_text(
                pinned_references, episode_payload, automatic_payload, bounded_project_index,
            )
            turn.candidates.append((
                memory_text,
                len(pinned_references) + len(automatic_payload),
                len(episode_payload),
            ))
            if automatic_payload or episode_payload or bounded_project_index is not None:
                turn.candidates.append((
                    _cross_session_context_text(pinned_references, []),
                    len(pinned_references), 0,
                ))
        mark("memoryRetrievalAndAssemblyMs", started)
    if not turn.candidates:
        turn.candidates.append((None, 0, 0))
    return turn
