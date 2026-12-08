from __future__ import annotations

import asyncio
import hashlib
import json
import math
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from sqlalchemy import inspect, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

import mato_loop_backend.agent.projection as agent_projection
from mato_loop_backend.agent.interaction_context import projection_copy, tool_batches
from mato_loop_backend.agent.projection import (
    _SUMMARY_EVIDENCE_MARKER,
    ContextError,
    ContextProjection,
    SummaryResult,
)
from mato_loop_backend.media.attachments import AttachmentService
from mato_loop_backend.models import ChatSession, ContextSummary, Message, MessageAttachment
from mato_loop_backend.providers.base import (
    HOST_RUNTIME_CONTEXT,
    MAX_PROVIDER_IMAGE_BYTES,
    MAX_PROVIDER_IMAGES,
    select_provider_images,
)
from mato_loop_backend.providers.output_budget import (
    generation_reserve,
    model_input_capacity,
    raw_input_budget,
)
from mato_loop_backend.settings.models import AgentRuntimeSettings, ModelConfig, TrustLevel
from mato_loop_backend.tools.snapshots import SNAPSHOT_MARKER

SummaryCallback = Callable[[str, int], Awaitable[SummaryResult]]
PrefixSummaryCallback = Callable[[str, int, list[dict[str, Any]]], Awaitable[SummaryResult | None]]


EstimateCallback = Callable[[list[dict[str, Any]]], Awaitable[int]]
SkillResultsLoader = Callable[[set[UUID]], Awaitable[dict[UUID, str]]]


def record_tool_previews(records: list[Message], projection: ContextProjection) -> bool:
    """Remember selected previews only after the provider accepted the request."""
    changed = False
    for item in records if projection.tool_preview_limits else ():
        if item.id not in projection.tool_preview_limits or getattr(item, "_interleaved_review", False):
            continue
        data = item.provider_data or {}
        host = data.get("_matoloop", {})
        limit = projection.tool_preview_limits[item.id]
        if "contextPreviewCharacters" not in host or host["contextPreviewCharacters"] != limit:
            item.provider_data = {**data, "_matoloop": {**host, "contextPreviewCharacters": limit}}
            changed = True
    return changed


async def load_missing_attachments(db: AsyncSession, records: list[Message]) -> None:
    # A partial reload of a Memory evidence message can unload its attachments
    # on the same ORM instance that is already in the conversation history.
    missing_ids = [state.identity[0] for item in records if isinstance(item, Message)
                   and (state := inspect(item)).persistent and "attachments" in state.unloaded]
    if missing_ids:
        await db.scalars(select(Message).where(Message.id.in_(missing_ids)).options(selectinload(Message.attachments)))


async def load_context_bodies(db: AsyncSession, records: list[Message], active_ids: set[UUID]) -> None:
    # Readback can reference an arbitrary earlier result, including another readback.
    may_read_back = any(call.get("name") in {"session_read", "session_tool_result_read"}
                        for item in records if item.role == "assistant"
                        for call in item.tool_calls or () if isinstance(call, dict))
    missing = [item.id for item in records if isinstance(item, Message)
               and "content" in inspect(item).unloaded
               and (may_read_back or item.id in active_ids or any(a.kind == "image" for a in item.attachments))]
    if missing:
        await db.scalars(select(Message).where(Message.id.in_(missing)))


def _projection_record(item: Message) -> SimpleNamespace:
    if isinstance(item, Message) and "content" in inspect(item).unloaded:
        # A covered tool body is not itself projected. Keep its identity for call pairing and checkpoints.
        snapshot = SimpleNamespace(**{column.key: getattr(item, column.key)
                                     for column in item.__table__.columns if column.key != "content"},
                                   content="", attachments=item.attachments)
    else:
        snapshot = projection_copy(item) if isinstance(item, Message) else SimpleNamespace(**vars(item))
    snapshot.attachments = [
        SimpleNamespace(**{column.key: getattr(attachment, column.key) for column in MessageAttachment.__table__.columns})
        if isinstance(attachment, MessageAttachment) else attachment
        for attachment in snapshot.attachments
    ]
    return snapshot


def _model_order(records: list[Message]) -> list[Message]:
    """Keep completed tool batches together when direct messages arrive during execution."""
    _, results = tool_batches(records)
    batches: dict[int, list[int]] = {}
    for (batch, _call_id), result in results.items():
        batches.setdefault(batch, []).append(result)
    moved = set(results.values())
    ordered = []
    for index, item in enumerate(records):
        if index in moved:
            continue
        ordered.append(item)
        ordered.extend(records[result] for result in sorted(batches.get(index, [])))
    return ordered


def runtime_context_message(content: str) -> dict[str, Any]:
    return {
        "role": "user",
        "content": f"<system-reminder>\nHost runtime state, not a new user request:\n{content}\n</system-reminder>",
        HOST_RUNTIME_CONTEXT: True,
    }


DISCOVERED_TOOLS_CONTEXT = "discovered tools"
PROJECTED_CONTEXT_UPDATE = "_host_projected_context_update"


def _discovered_tools_update(before: str, after: str) -> str:
    previous, current = json.loads(before or "{}"), json.loads(after or "{}")
    if not previous:
        header = (
            'Already loaded tools. Call these via call_tool with {"name": "<tool>", "arguments": {...}}. '
            "A question mark marks an optional argument. Use the existing discovery result for full parameter details; "
            "do not search again just to find a listed tool."
        )
    else:
        header = "Loaded tool catalog changed:"
    return "\n".join([
        header,
        *(f"- {('Changed: ' if name in previous else 'New: ') if previous else ''}{name}({signature})"
          for name, signature in current.items() if previous.get(name) != signature),
        *(f"- No longer listed: {name}. Do not rely on the earlier catalog entry."
          for name in sorted(previous.keys() - current.keys())),
    ])


def project_context_updates(
    messages: list[dict[str, Any]], records: list[Message],
    current: dict[str, tuple[str, dict]], authorized: Callable[[dict], bool],
    *, delta_renderers: dict[str, Callable[[str, str], str]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict]]:
    """Replay authorized observations at their original exchange, then append changes."""
    renderers = {DISCOVERED_TOOLS_CONTEXT: _discovered_tools_update, **(delta_renderers or {})}
    history = {
        str(record.id): (record.provider_data or {}).get("_matoloop", {}).get("contextUpdates", [])
        for record in records if not getattr(record, "_interleaved_review", False)
    }
    replay: dict[str, list[dict[str, Any]]] = {}
    previous = {}
    anchor = None
    for message in messages:
        if (source := message.get("source_message_id")) not in history:
            continue
        anchor = source
        updates = []
        for update in history[source]:
            if update["key"] in current and authorized(update):
                key = update["key"]
                if (key == DISCOVERED_TOOLS_CONTEXT or "base" in update) and update.get("base") != hashlib.sha256(
                    previous.get(key, {}).get("content", "").encode(),
                ).hexdigest():
                    # A checkpoint or trust change may hide the baseline for this delta.
                    continue
                previous[key] = update
                updates.append({**runtime_context_message(update["text"]), PROJECTED_CONTEXT_UPDATE: True})
        if updates:
            replay[source] = updates
    projected = []
    source = None
    for index, message in enumerate(messages):
        projected.append(message)
        source = message.get("source_message_id") or source
        if (index + 1 == len(messages) or messages[index + 1].get("source_message_id")
                or not messages[index + 1].get(HOST_RUNTIME_CONTEXT)):
            projected.extend(replay.pop(source, ()))
            source = None
    pending = []
    for key, (content, binding) in current.items():
        prior = previous.get(key)
        if prior is None and not content:
            continue
        if prior is not None and (content, binding) == (prior["content"], prior["binding"]):
            continue
        base = None
        if key in renderers:
            before = prior["content"] if prior is not None else ""
            text = renderers[key](before, content)
            base = hashlib.sha256(before.encode()).hexdigest()
        elif content and prior is None:
            text = content
        elif content:
            text = f"This {key} update replaces all earlier {key} context.\n\n{content}"
        else:
            text = f"The previous {key} context no longer applies."
        projected.append({**runtime_context_message(text), PROJECTED_CONTEXT_UPDATE: True})
        if anchor:
            pending.append({"anchor": anchor, "key": key, "content": content, "binding": binding, "text": text,
                            **({"base": base} if base is not None else {})})
    return projected, pending


def record_context_updates(records: list[Message], updates: list[dict]) -> None:
    for update in updates:
        record = next((item for item in reversed(records) if str(item.id) == update["anchor"]), None)
        if record is None:
            continue
        data = record.provider_data or {}
        host = data.get("_matoloop", {})
        record.provider_data = {**data, "_matoloop": {
            **host, "contextUpdates": [*host.get("contextUpdates", []), update],
        }}


def context_stamp(records: list[Message], key: str, content: str, *, host_turn: Message | None = None) -> list[str] | None:
    users = (item for item in reversed(records) if item.role == "user" and item.error_code is None)
    current = host_turn if host_turn is not None else next(users, None)
    if current is None or not content:
        return None
    digest = hashlib.sha256(content.encode()).hexdigest()
    def saved(item: Message):
        host = (item.provider_data or {}).get("_matoloop", {})
        return host.get("turnContextAnchors", {}).get(key)

    stamp = saved(current)
    if not stamp and host_turn is None:
        for previous in users:
            host = (previous.provider_data or {}).get("_matoloop", {})
            stamp = saved(previous)
            # An offline rejection persists the user message but never prepares a model request.
            if stamp or "turnContextAnchors" in host or "agentProfileInstructions" in host:
                break
    return stamp if isinstance(stamp, list) and len(stamp) == 2 and stamp[0] == digest else [digest, str(current.id)]


def with_runtime_context(
    messages: list[dict[str, Any]], block: dict[str, Any], *, anchor: str | None = None,
) -> list[dict[str, Any]]:
    if anchor:
        for i, item in enumerate(messages):
            if item["role"] == "user" and item.get("source_message_id") == anchor:
                return [*messages[:i + 1], block, *messages[i + 1:]]
    # Earlier runtime blocks are user-role too: keep them together before the turn's tool exchanges.
    pos = next((i + 1 for i in range(len(messages) - 1, -1, -1) if messages[i]["role"] == "user"), len(messages))
    return [*messages[:pos], block, *messages[pos:]]


def place_turn_context(messages: list[dict[str, Any]], records: list[Message], key: str, content: str, *,
                       host_turn: Message | None = None):
    stamp = context_stamp(records, key, content, host_turn=host_turn)
    anchor = stamp[1] if stamp else None
    if stamp and not any(m.get("source_message_id") == anchor for m in messages):
        anchor = next((m["source_message_id"] for m in reversed(messages)
                       if m["role"] == "user" and m.get("source_message_id")), None)
        stamp = [stamp[0], anchor] if anchor else None
    return with_runtime_context(messages, runtime_context_message(content), anchor=anchor), stamp


class ContextManager:
    @staticmethod
    async def build(
        db: AsyncSession,
        *,
        chat_session: ChatSession,
        records: list[Message],
        system_prompt: str,
        tool_schemas: list[dict[str, Any]],
        model: ModelConfig,
        settings: AgentRuntimeSettings,
        summarize: SummaryCallback,
        estimate_request: EstimateCallback,
        summarize_fitted: Callable[[Callable[[int], str], int], Awaitable[SummaryResult]] | None = None,
        summarize_prefix: PrefixSummaryCallback | None = None,
        target_trust_level: TrustLevel = TrustLevel.PUBLIC,
        memory_context: str | None = None,
        memory_contexts: dict[UUID, str] | None = None,
        session_contexts: dict[UUID, str | dict[str, str]] | None = None,
        skill_results: dict[UUID, str] | None = None,
        load_skill_results: SkillResultsLoader | None = None,
        runtime_instructions: str = "",
        runtime_context: str | None = None,
        live_tool_calls: dict[UUID, list[dict[str, Any]]] | None = None,
        attachment_service: AttachmentService | None = None,
        tool_snapshots: list[dict[str, Any]] | None = None,
        pdf_context: dict[str, dict] | None = None,
        pseudonymization_enabled: bool = False,
        available_secret_references: set[str] | None = None,
        runtime_history: dict[UUID, str] | None = None,
        revocable_context: str = "",
        project_updates: Callable[[list[dict[str, Any]]], list[dict[str, Any]]] | None = None,
    ) -> ContextProjection:
        """Budget original projections with raw request estimates, before slack and safety."""
        provider_estimate = estimate_request

        async def estimate_request(messages: list[dict[str, Any]]) -> int:
            # The fitting recipe is host-only and makes identical candidate bodies
            # look different to request preparation's reuse check.
            return await provider_estimate([
                {key: value for key, value in message.items() if key not in agent_projection._TOOL_PREVIEW_METADATA}
                if agent_projection._HOST_TOOL_PREVIEW_ID in message else message
                for message in messages
            ])

        # Reorder only the model's view; persisted timestamps and message order stay intact.
        records = [item for item in records if item.error_code is None]
        canonical_positions = {item.id: index for index, item in enumerate(records)}
        records = _model_order(records)
        interleaved_start = next((i for i, item in enumerate(records)
                                  if getattr(item, "_interleaved_review", False)), len(records))
        reserved_output_tokens = generation_reserve(model)
        input_budget = raw_input_budget(model_input_capacity(
            model, reserved_output_tokens, settings.safety_reserve_tokens,
        ))
        if input_budget <= 0:
            raise ContextError("agent.contextWindowTooSmall")
        trigger_tokens = min(
            input_budget,
            raw_input_budget(model_input_capacity(
                model, reserved_output_tokens, settings.safety_reserve_tokens,
                ratio=settings.compaction_trigger_ratio or 1.0,
            )),
        )
        # OpenCode headroom: 15% of the window, at least 16,000 tokens once the window can spare it.
        # An explicit ratio keeps the configured policy; the hard input budget always applies.
        capacity = min(model.context_window_tokens, model.discovered_max_prompt_tokens or model.context_window_tokens)
        if settings.compaction_trigger_ratio is None:
            reserve = max(math.floor(capacity * 0.15), 16_000 if capacity >= 32_000 else 0)
            trigger_tokens = min(input_budget, max(1, capacity - reserve))
        latest = await db.scalar(
            select(ContextSummary)
            .where(ContextSummary.session_id == chat_session.id)
            .order_by(ContextSummary.created_at.desc(), ContextSummary.id.desc())
            .limit(1)
        )
        active_records = records

        if latest is not None:
            boundary = next(
                (
                    index
                    for index, item in enumerate(records)
                    if item.id == latest.covered_through_message_id
                ),
                None,
            )
            if boundary is not None and boundary < interleaved_start:
                covered = canonical_positions[latest.covered_through_message_id]
                active_records = [item for item in records if canonical_positions[item.id] > covered]
            else:
                latest = None

        characters_per_token = model.characters_per_token
        pending_summary: ContextSummary | None = None
        await load_missing_attachments(db, records)
        await load_context_bodies(db, records, {item.id for item in active_records})
        # Only the projection view crosses the thread boundary; originals stay
        # attached to this session for updating replay and compaction state.
        projection_records = {item.id: _projection_record(item) for item in records}
        current_user = next((item for item in reversed(records) if item.role == "user"), None)
        host_turn = agent_projection.shell_completion_turn(
            records, attachment_service.run_id if attachment_service else None, target_trust_level,
        )
        reminder_anchor = host_turn if host_turn is not None else current_user
        runtime_stamp = None
        revocable_stamp = None
        reminders = {str(message_id): text for message_id, text in (runtime_history or {}).items()}
        for item in records:
            if agent_projection.shell_completion_visible(item, target_trust_level):
                saved = item.provider_data["_matoloop"].get("runtimeContext")
                if isinstance(saved, dict) and saved.get("replaySafe") is True and isinstance(saved.get("text"), str):
                    reminders[str(item.id)] = saved["text"]
        # Older runtime snapshots may contain the retired Git workspace block.
        reminders = {
            anchor: "\n\n".join(part for part in text.split("\n\n")
                                  if not part.startswith("Git workspace context:\n")
                                  and part != "The current working directory is outside a Git repository.")
            for anchor, text in reminders.items()
        }
        if host_turn is not None and runtime_context:
            reminders[str(host_turn.id)] = runtime_context
        tool_history = (agent_projection._ToolHistory(list(projection_records.values()))
                        if load_skill_results is not None else None)

        async def finish(messages: list[dict[str, Any]], estimated: int, *, compacted: bool = False) -> ContextProjection:
            if tool_schemas and current_user is not None and current_user.attachments and estimated < trigger_tokens:
                # Optional upload text must not influence history fitting or compaction.
                remaining = min(agent_projection.MAX_ATTACHMENT_EXCERPT_CHARACTERS,
                                int((trigger_tokens - estimated) * characters_per_token))
                excerpts = await asyncio.to_thread(
                    agent_projection.upload_text_excerpts, projection_records[current_user.id],
                    attachment_service, remaining, pdf_context,
                )
                if excerpts:
                    candidate = with_runtime_context(messages, {
                        "role": "user", "content": "\n\n".join(excerpts), HOST_RUNTIME_CONTEXT: True,
                    })
                    with_excerpts = await estimate_request(candidate)
                    if with_excerpts <= trigger_tokens:
                        messages, estimated = candidate, with_excerpts
            readback_limits = dict(agent_projection._readback_limits(messages))
            preview_limits = {
                UUID(message[agent_projection._HOST_TOOL_PREVIEW_ID]): message.get(agent_projection._HOST_TOOL_PREVIEW_LIMIT)
                for message in messages if agent_projection._HOST_TOOL_PREVIEW_ID in message
            }
            result_diagnostics = {}
            for message in messages:
                if message.get("role") != "tool" or not (source := message.get("source_message_id")):
                    continue
                if (limit := message.get(agent_projection._HOST_TOOL_PREVIEW_LIMIT)) is not None:
                    result_diagnostics[source] = {
                        "reason": "output-budget",
                        "representation": (
                            "reference" if message["content"] == message[agent_projection._HOST_TOOL_PREVIEW_REFERENCE]
                            else "preview"
                        ),
                        "previewCharacters": limit,
                    }
                elif message.get(agent_projection._HOST_TOOL_RESULT_REFERENCE):
                    result_diagnostics[source] = {"representation": "preview-or-reference"}
            changed = False
            if reminder_anchor is not None:
                data = reminder_anchor.provider_data or {}
                host = data.get("_matoloop", {})
                anchors = host.get("turnContextAnchors", {})
                updated_anchors = dict(anchors)
                if runtime_stamp:
                    updated_anchors["runtime"] = runtime_stamp
                if revocable_stamp:
                    updated_anchors["access"] = revocable_stamp
                if updated_anchors != anchors:
                    reminder_anchor.provider_data = {**data, "_matoloop": {**host, "turnContextAnchors": updated_anchors}}
                    changed = True
                data = reminder_anchor.provider_data or {}
                host = data.get("_matoloop", {})
                # Keep this turn's reminder so later state changes append instead of moving it.
                saved = ({"text": runtime_context, "replaySafe": True}
                         if runtime_stamp and runtime_stamp[1] == str(reminder_anchor.id) else host.get("runtimeContext"))
                updated_host = {**host, **({"runtimeContext": saved} if saved else {})}
                if updated_host != host:
                    reminder_anchor.provider_data = {**data, "_matoloop": updated_host}
                    changed = True
            for item in (active_records if readback_limits else ()):
                if item.id not in readback_limits or getattr(item, "_interleaved_review", False):
                    continue
                data = item.provider_data or {}
                host = data.get("_matoloop", {})
                limit = readback_limits[item.id]
                if host.get("readbackPageCharacters") != limit:
                    item.provider_data = {**data, "_matoloop": {**host, "readbackPageCharacters": limit}}
                    changed = True
            if changed or pending_summary is not None:
                await db.commit()
            agent_projection._strip_projection_metadata(messages)
            return ContextProjection(
                messages, estimated, input_budget, compacted=compacted, context_summary=pending_summary,
                checkpoint_reason=(("image-limit" if media_checkpoint else "context-limit") if compacted else None),
                reserved_output_tokens=reserved_output_tokens,
                tool_preview_limits=preview_limits,
                tool_result_diagnostics=result_diagnostics,
            )

        async def project(
            summary: ContextSummary | None, selected: list[Message]
        ) -> tuple[list[dict[str, Any]], int]:
            nonlocal skill_results, runtime_stamp, revocable_stamp
            # Coverage stays contiguous. The current request is a projection-only anchor, never
            # added back to active_records or summarized a second time after reload.
            if current_user is not None and all(item.id != current_user.id for item in selected):
                selected = [current_user, *selected]
            selected_records = [projection_records[item.id] for item in selected]
            if load_skill_results is not None:
                references = {
                    item.id for item in selected if item.role == "tool"
                    and not (item.provider_data or {}).get("_matoloop", {}).get("contextOutputOmitted")
                }
                assert tool_history is not None
                readers = tool_history.reader_sources
                references.update(readers[item][0].id for item in list(references) if item in readers)
                skill_results = await load_skill_results(references)
            projected_summary = (SimpleNamespace(content=agent_projection.checkpoint_text(summary.content),
                                 covered_through_message_id=summary.covered_through_message_id) if summary else None)
            attachment_characters = agent_projection.MAX_ATTACHMENT_EXCERPT_CHARACTERS
            while True:
                messages = await asyncio.to_thread(
                    agent_projection._projection_messages,
                    system_prompt,
                    projected_summary,
                    selected_records,
                    target_trust_level,
                    memory_context=memory_context,
                    memory_contexts=memory_contexts,
                    session_contexts=session_contexts,
                    skill_results=skill_results,
                    tool_history=tool_history,
                    tool_snapshots=tool_snapshots,
                    tool_snapshot_characters=int(input_budget * 0.05 * characters_per_token),
                    runtime_instructions=runtime_instructions,
                    include_attachment_text=not tool_schemas,
                    attachment_service=attachment_service,
                    pdf_context=pdf_context,
                    pseudonymization_enabled=pseudonymization_enabled,
                    attachment_text_characters=attachment_characters,
                    available_records=list(projection_records.values()),
                    characters_per_token=characters_per_token,
                    live_tool_calls=live_tool_calls,
                    track_tool_previews=True,
                    available_secret_references=available_secret_references,
                )
                if reminders:
                    replayed = []
                    for message in messages:
                        replayed.append(message)
                        if message["role"] == "user" and (text := reminders.get(message.get("source_message_id"))):
                            replayed.append(runtime_context_message(text))
                    messages = replayed
                if runtime_context:
                    runtime_stamp = context_stamp(records, "runtime", runtime_context, host_turn=host_turn)
                    anchor = runtime_stamp[1] if runtime_stamp else None
                    if anchor not in reminders or not any(message.get("source_message_id") == anchor for message in messages):
                        messages, runtime_stamp = place_turn_context(messages, records, "runtime", runtime_context, host_turn=host_turn)
                if revocable_context:
                    messages, revocable_stamp = place_turn_context(messages, records, "access", revocable_context, host_turn=host_turn)
                if project_updates is not None:
                    messages = project_updates(messages)
                total = await estimate_request(messages)
                if total > trigger_tokens:
                    # Leave room for the next exchange without changing context limits.
                    total = await agent_projection._fit_fresh_readbacks(
                        messages, total, max(0, trigger_tokens - reserved_output_tokens),
                        characters_per_token, estimate_request,
                    )
                if not pdf_context or total <= input_budget or attachment_characters == 0:
                    return messages, total
                attachment_characters = max(0, min(
                    attachment_characters // 2,
                    attachment_characters - int((total - input_budget) * characters_per_token),
                ))

        messages, estimated = await project(latest, active_records)
        def image_pressure(candidate: list[dict[str, Any]]) -> bool:
            if not model.supports_image_input:
                return False
            images = select_provider_images(
                candidate, target_trust_level=target_trust_level.value,
                max_images=MAX_PROVIDER_IMAGES + 1, max_bytes=2**63 - 1,
            )
            return (len(images) > MAX_PROVIDER_IMAGES
                    or sum(image.attachment["size_bytes"] for image in images) > MAX_PROVIDER_IMAGE_BYTES)

        media_checkpoint = image_pressure(messages)
        if estimated <= max(1, trigger_tokens) and not media_checkpoint:
            return await finish(messages, estimated)

        def has_retained_previews() -> bool:
            return any(
                agent_projection._HOST_TOOL_PREVIEW_LIMIT in message
                and not message.get(agent_projection._HOST_NEW_TOOL_PREVIEW)
                for message in messages
            )

        preview_inputs: dict[str, str] = {}

        async def fit_previews(goal: int, previews: list[dict[str, Any]]) -> None:
            nonlocal estimated
            if not previews or estimated <= goal:
                return
            originals = [preview_inputs.setdefault(message[agent_projection._HOST_TOOL_PREVIEW_ID], message["content"])
                         for message in previews]
            sizes = sorted((len(message["content"]) for message in previews), reverse=True)
            limit = sizes[0]
            for attempt in range(3):
                overflow = math.ceil((estimated - goal) * characters_per_token)
                # Share the reduction among the large outputs; leave short ones intact.
                if attempt == 0:
                    for count, size in enumerate(sizes, 1):
                        next_size = sizes[count] if count < len(sizes) else 0
                        reduction = (size - next_size) * count
                        if overflow <= reduction:
                            limit = max(0, size - (overflow + count - 1) // count)
                            break
                        overflow -= reduction
                    else:
                        limit = 0
                else:
                    limit = max(0, limit - (overflow + len(previews) - 1) // len(previews)) if attempt == 1 else 0
                shortened_outputs = [
                    agent_projection._tool_preview(
                        {**message, "content": original}, limit,
                        pseudonymization_enabled=pseudonymization_enabled,
                    )
                    for message, original in zip(previews, originals, strict=True)
                ]
                for message, shortened in zip(previews, shortened_outputs, strict=True):
                    message["content"] = shortened
                estimated = await estimate_request(messages)
                if estimated <= goal or limit == 0:
                    break
            for message, original in zip(previews, originals, strict=True):
                message[agent_projection._HOST_TOOL_PREVIEW_LIMIT] = limit if message["content"] != original else None

        async def fit_new_previews(goal: int, *, latest_only: bool = False) -> None:
            await fit_previews(goal, [
                message for message in messages
                if message.get(agent_projection._HOST_NEW_TOOL_PREVIEW)
                and (not latest_only or message.get(agent_projection._HOST_FRESH_TOOL_PREVIEW))
            ])

        # Use headroom when it keeps the whole new result. If that result still
        # needs fitting, aim for the soft trigger to leave space for the next round.
        extending_previews = has_retained_previews() and any(
            message.get(agent_projection._HOST_FRESH_TOOL_PREVIEW) for message in messages
        )
        if extending_previews and estimated <= input_budget and not media_checkpoint:
            return await finish(messages, estimated)
        fit_goal = min(trigger_tokens, input_budget) - reserved_output_tokens
        await fit_new_previews(fit_goal, latest_only=True)
        if not media_checkpoint and (estimated <= trigger_tokens or (extending_previews and estimated <= input_budget)):
            return await finish(messages, estimated)

        canonical_active = sorted(canonical_positions[item.id] for item in active_records)
        def checkpoint_boundary(turns: int, *, within_turn: bool) -> int:
            boundary = agent_projection._compaction_boundary(
                active_records, agent_projection._protected_start(active_records, turns), within_turn=within_turn,
            )
            # Only canonical completed prefixes may become shared durable summaries.
            boundary = min(boundary, next((i for i, item in enumerate(active_records)
                if getattr(item, "_interleaved_review", False) or (host_turn is not None and item.id == host_turn.id)), len(active_records)))
            safe = {0}
            high_position = -1
            for index, item in enumerate(active_records[:boundary], 1):
                high_position = max(high_position, canonical_positions[item.id])
                if high_position == canonical_active[index - 1]:
                    safe.add(index)
            boundary = agent_projection._compaction_boundary(active_records, max(safe), within_turn=False)
            while boundary not in safe:
                boundary = agent_projection._compaction_boundary(active_records, boundary - 1, within_turn=False)
            return boundary

        protected_start = checkpoint_boundary(settings.protected_recent_turns, within_turn=estimated > trigger_tokens)
        # A completed turn belongs to the old prefix. Replace it at a summary boundary,
        # rather than changing previously sent result pages in place to fit the next turn.
        compacted = False
        target_tokens = min(trigger_tokens, max(256, int(input_budget * settings.compaction_target_ratio)))
        summary_reserve = max(256, target_tokens // 3)
        summary_overhead = math.ceil(2_256 / characters_per_token)
        base_messages = messages

        async def fit_retained_history(boundary: int) -> None:
            nonlocal messages, estimated
            messages, estimated = await project(None, active_records[boundary:])
            preview_inputs.clear()
            await fit_new_previews(max(0, target_tokens - summary_reserve - summary_overhead))

        if protected_start or latest is not None:
            await fit_retained_history(protected_start)
        elif estimated > input_budget:
            await fit_new_previews(fit_goal)
        if estimated > input_budget:
            # Recent completed turns are a preference, not a reason to block a follow-up.
            later = checkpoint_boundary(1, within_turn=False)
            if later > protected_start:
                protected_start = later
                await fit_retained_history(protected_start)
        if protected_start or latest is not None:
            prefix = active_records[:protected_start]
            suffix = active_records[protected_start:]
            # Keep the newest completed messages as bounded text beside the summary.
            tail_tokens = max(0, min(15_000, target_tokens - estimated - summary_reserve - summary_overhead))
            # Use only what the normal projection made visible, never raw canonical text.
            # Shell job evidence and captured readbacks stay in the source chat, not a shared summary.
            shell_updates = {str(item) for item in agent_projection.shell_job_result_ids(records)}
            shell_updates.update(str(item.id) for item in prefix if agent_projection._shell_job_results(item) is not None)
            wire_history = {message.get("source_message_id"): message
                            for message in agent_projection.model_browser_observations(base_messages)
                            if message.get("source_message_id") not in shell_updates}
            transcript = []
            raw_results: set[UUID | tuple[UUID, str]] = set()
            for item in prefix:
                if wire := wire_history.get(str(item.id)):
                    entry = _projection_record(item)
                    entry.content = wire.get("content") or ""
                    entry.tool_calls = wire.get("tool_calls") or []
                    entry.created_at = None  # The projected user text already contains its timestamp.
                    entry.provider_data = {}
                    transcript.append(entry)
                    raw_results.add(item.id)
            tail_start = agent_projection._checkpoint_tail_start(
                transcript, int(tail_tokens * characters_per_token), raw_results=raw_results,
                keep_all=bool(latest is not None and agent_projection._CHECKPOINT_RECENT_OPEN in latest.content),
            )
            recent = agent_projection._checkpoint_recent_text(transcript[tail_start:], raw_results)
            def projected_prefix(boundary):
                cut = next((i for i, message in enumerate(base_messages)
                            if boundary is not None and message.get("source_message_id") == str(boundary.id)), 0)
                if any(message.get("source_message_id") in shell_updates for message in base_messages[:cut]):
                    # Preserve the fast path only for an authorized, intact wire prefix.
                    return []
                result = [dict(message) for message in base_messages[:cut]]
                agent_projection._strip_projection_metadata(result)
                return result

            # First try all completed exchanges, including the last request's exact wire history.
            summary_prefix = projected_prefix(suffix[0] if suffix else None)
            if current_user is not None and any(item.id == current_user.id for item in prefix):
                summary_prefix = []
            def fit_source(limit: int) -> str:
                return agent_projection._summary_source(latest, transcript[:tail_start], max_characters=limit,
                                                        raw_results=raw_results, recent_records=transcript[tail_start:])

            source = fit_source(int(max(0, input_budget - summary_overhead - reserved_output_tokens) * characters_per_token))
            output_tokens = max(1, input_budget - estimated - summary_overhead
                                - agent_projection.estimate_tokens(recent, characters_per_token))
            result = await summarize_prefix(source, output_tokens, summary_prefix) if summarize_prefix else None
            if result is None:
                result = (await summarize_fitted(fit_source, output_tokens) if summarize_fitted is not None
                          else await summarize(source, output_tokens))
            content = result.content.strip()
            if not content:
                raise ContextError("agent.compactionFailed")
            if latest is not None and source.startswith(agent_projection.INCREMENTAL_SUMMARY) and not result.is_fallback and agent_projection.valid_compaction_summary(
                content, incremental=True,
            ):
                content = agent_projection.merge_compaction_summary(agent_projection.checkpoint_text(latest.content), content)
            if prefix:
                covered_through_message_id = max(prefix, key=lambda item: canonical_positions[item.id]).id
            else:
                assert latest is not None
                covered_through_message_id = latest.covered_through_message_id
            content = "<summary>\n" + content.split(_SUMMARY_EVIDENCE_MARKER, 1)[0].strip() + "\n</summary>"
            content += agent_projection._summary_evidence(transcript, earlier=records[0])
            content = agent_projection.CHECKPOINT_HEADER + json.dumps({
                "acceptedPrefix": result.used_prefix,
                "cachedInputTokens": result.cached_input_tokens,
            }) + "\n" + content
            pending_summary = ContextSummary(
                session_id=chat_session.id,
                covered_through_message_id=covered_through_message_id,
                previous_summary_id=latest.id if latest else None,
                content=content + recent,
                estimated_tokens=agent_projection.estimate_tokens(content + recent, characters_per_token),
                model_config_id=result.model_config_id,
                is_fallback=result.is_fallback,
            )
            latest = pending_summary
            messages, estimated = await project(latest, suffix)
            preview_inputs.clear()
            compacted = True
            await fit_new_previews(target_tokens)

        if estimated > input_budget and any(message.get(SNAPSHOT_MARKER) for message in messages):
            messages = [message for message in messages if not message.get(SNAPSHOT_MARKER)]
            estimated = await estimate_request(messages)
        if estimated > trigger_tokens:
            await fit_new_previews(fit_goal)
        if estimated > input_budget:
            estimated = await agent_projection._fit_fresh_readbacks(
                messages, estimated, input_budget, characters_per_token, estimate_request, minimum=1,
            )
        if estimated > input_budget:
            raise ContextError("agent.contextWindowExceeded")
        if pending_summary is not None:
            db.add(pending_summary)
        return await finish(messages, estimated, compacted=compacted)
