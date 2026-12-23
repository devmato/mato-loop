"""Resolve a virtual chat selection once, before assembling the agent context."""
from __future__ import annotations

import time
from uuid import UUID

from sqlalchemy import JSON, String, and_, func, or_, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from mato_loop_backend.agent.run_contracts import AgentRunError
from mato_loop_backend.diagnostics.service import schedule_diagnostic_event
from mato_loop_backend.models import AgentRun, ChatSession, Message, MessageAttachment
from mato_loop_backend.providers import adaptive_classifier
from mato_loop_backend.providers.adaptive_config import resolve_targets
from mato_loop_backend.providers.settings_service import provider as model_provider
from mato_loop_backend.settings import (
    AiSettings,
    ReasoningEffort,
    TrustLevel,
    effective_model_pseudonymization,
    effective_model_trust,
    load_effective_ai,
)
from mato_loop_backend.settings.models import LlmProviderConfig, MemoryPolicy, ModelConfig


def virtual_model_id(metadata: dict) -> str | None:
    return metadata.get("virtualModelId") or (metadata.get("adaptive") or {}).get("virtualId")


def _restricted_target(target: ModelConfig, owner: LlmProviderConfig, trust: TrustLevel) -> ModelConfig:
    return target.model_copy(update={
        "trust_level": TrustLevel.PUBLIC if trust == TrustLevel.PUBLIC else target.trust_level,
        "pseudonymization_enabled": True if owner.pseudonymization_enabled else target.pseudonymization_enabled,
        "memory_policy": MemoryPolicy.DENY if owner.memory_policy == MemoryPolicy.DENY else target.memory_policy,
    })


def virtual_target(ai: AiSettings, virtual_id: str | None, target: ModelConfig | None) -> ModelConfig | None:
    """Apply the virtual provider's limits to this run only, never to direct use."""
    if not virtual_id or target is None:
        return target
    virtual = next((m for m in ai.models if str(m.id) == virtual_id and m.enabled), None)
    if not virtual:
        return None
    owner = next((p for p in ai.providers if p.id == virtual.provider_id and p.enabled), None)
    if not owner or owner.adapter_type != "adaptive":
        return None
    try:
        routes = resolve_targets(ai, owner, virtual)
    except ValueError:
        return None
    if not any(model.id == target.id for role, (model, _) in routes.items() if role != "classifier"):
        return None
    return _restricted_target(target, owner, owner.trust_level)


def apply_run_target(ai: AiSettings, run: AgentRun, metadata: dict) -> None:
    """Keep the chosen effort across tool rounds, retries and inherited work."""
    route = metadata.get("adaptive")
    if route and route.get("targetId") == str(run.model_config_id):
        ai.default_model_id = run.model_config_id
        effort = route.get("reasoningEffort")
        ai.reasoning_effort = ReasoningEffort(effort) if effort else None


async def _previous_turns(db: AsyncSession, message: Message):
    reply = aliased(Message)
    meta = reply.provider_data["_matoloop"]
    marker = meta["runId"].as_string()
    # Forks keep run markers but not run rows. A local run's status always wins.
    local = and_(AgentRun.session_id == message.session_id, AgentRun.status == "completed")
    local_ids = select(AgentRun.id.cast(String)).where(AgentRun.session_id == message.session_id).correlate(None)
    copied = and_(
        AgentRun.id.is_(None), marker.is_not(None), marker.not_in(local_ids),
        meta["historicalError"].is_(None), meta["origin"].as_string().is_distinct_from("host"),
        meta["continuationSegment"].as_boolean().is_not(True),
        or_(reply.tool_calls.is_(None), reply.tool_calls == JSON.NULL, reply.tool_calls == []),
    )

    host = Message.provider_data["_matoloop"]
    run_id = func.coalesce(AgentRun.id.cast(String), marker)
    # Retries reuse the input and record their own run ID in its tool limit snapshot.
    original = func.coalesce(
        Message.id == AgentRun.input_message_id,
        or_(host["requestId"].as_string() == run_id, host["maxToolCallsByRun"].has_key(run_id)),
    )
    # Keep corrections in order, but never include them without the original request.
    text = func.string_agg(Message.content, aggregate_order_by("\n\n", Message.created_at, Message.id))
    prompt = select(text).where(
        Message.session_id == message.session_id, Message.role == "user", Message.created_at <= reply.created_at,
        host["source"]["noteOnly"].as_boolean().is_distinct_from(True), host["shellJobSessionId"].as_string().is_(None),
        or_(original, host["continuationRunId"].as_string() == run_id),
    ).having(func.bool_or(original)).correlate(reply, AgentRun).scalar_subquery()

    result = await db.execute(
        select(prompt, reply.content).select_from(reply).outerjoin(AgentRun, AgentRun.result_message_id == reply.id)
        .where(
            reply.session_id == message.session_id, reply.created_at < message.created_at,
            reply.role == "assistant", reply.generation_status == "completed",
            reply.error_code.is_(None), reply.content != "", or_(local, copied),
        ).order_by(reply.created_at.desc(), reply.id.desc()).limit(5)
    )
    return [(ask, answer) for ask, answer in result.tuples().all() if ask is not None]


async def resolve_adaptive(
    db: AsyncSession, session: ChatSession, run: AgentRun, message: Message,
    ai: AiSettings, virtual: ModelConfig, owner: LlmProviderConfig, *, continuation: bool = False,
) -> None:
    if message.session_id != session.id or session.id != run.session_id:
        raise AgentRunError("session.queueContextChanged")
    data = message.provider_data or {}
    host = data.get("_matoloop", {})
    try:
        targets = resolve_targets(ai, owner, virtual)
    except ValueError as exc:
        raise AgentRunError("session.modelUnavailable") from exc
    started = time.monotonic()
    diagnostics = {} if getattr(run, "_diagnostics_active", False) else None
    if continuation:
        # Never route a background completion based on tool output or reclassify a running task.
        anchor = message
        if request_id := host.get("shellRequestId"):
            anchor = await db.get(Message, UUID(request_id))
        if not anchor or anchor.session_id != session.id:
            raise AgentRunError("session.queueContextChanged")
        saved = (anchor.provider_data or {}).get("_matoloop", {}).get("adaptive", {})
        role = saved.get("tier")
        if (saved.get("virtualId") != str(virtual.id) or role not in ("fast", "thorough", "expert")
                or saved.get("targetId") != str(targets[role][0].id)):
            raise AgentRunError("session.queueContextChanged")
    else:
        classifier, effort = targets["classifier"]
        classifier_provider = model_provider(ai, classifier.provider_id)
        if owner.pseudonymization_enabled:
            classifier = classifier.model_copy(update={"pseudonymization_enabled": True})
        previous = await _previous_turns(db, message)
        attached = await db.scalar(select(MessageAttachment.id).where(
            MessageAttachment.message_id == message.id,
        ).limit(1))
        # Do not keep workspace/session locks during the helper call.
        await db.commit()
        try:
            tier = await adaptive_classifier.classify(
                db, user_id=session.user_id, session_id=session.id,
                model=classifier, provider=classifier_provider, reasoning_effort=effort,
                request=message.content, previous_turns=previous,
                has_attachments=attached is not None, diagnostics=diagnostics,
            )
        except (ValueError, TimeoutError) as exc:
            raise AgentRunError("adaptive.classificationFailed") from exc
        # When the referent is unclear, use the normal conversation to resolve it, never a fourth model.
        role = {0: "thorough", 1: "fast", 2: "thorough", 3: "expert"}.get(tier)
        if role is None:
            raise AgentRunError("adaptive.classificationFailed")
        current = await load_effective_ai(db, session.user_id)
        try:
            live = resolve_targets(current, owner, virtual)
        except ValueError as exc:
            raise AgentRunError("session.queueContextChanged") from exc
        if (live != targets or any(model_provider(current, m.provider_id) != model_provider(ai, m.provider_id)
                                  for m, _ in targets.values())):
            raise AgentRunError("session.queueContextChanged")

    target, effort = targets[role]
    target = _restricted_target(target, owner, owner.trust_level)
    provider = model_provider(ai, target.provider_id)
    trust = effective_model_trust(provider, target)
    run.model_config_id = target.id
    run.model_name = target.name or target.model_id
    run.trust_level = trust.value
    run.pseudonymization_enabled = effective_model_pseudonymization(provider, target)
    route = {
        "virtualId": str(virtual.id), "targetId": str(target.id), "tier": role,
        "reasoningEffort": effort.value if effort is not None else None,
        "durationMs": round((time.monotonic() - started) * 1000),
        "classification": None if continuation else tier,
    }
    message.provider_data = {**data, "_matoloop": {**host, "adaptive": route}}
    if diagnostics is not None:
        schedule_diagnostic_event(session.user_id, "adaptive.resolved", component="agent",
                                  session_id=session.id, run_id=run.id, payload={**route, **diagnostics})
