"""Authorize skill content for projection at its original tool exchange."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.files.service import RootFileService
from mato_loop_backend.models import Message
from mato_loop_backend.permissions.policy import (
    PermissionDecision,
    PermissionRequest,
    skill_load_permission,
)
from mato_loop_backend.providers.base import ToolCall
from mato_loop_backend.settings.models import SkillDefinition, TrustLevel
from mato_loop_backend.skills import RunSkillState, SkillService

UNAVAILABLE_SKILL_REFERENCE = '{"skillReferenceUnavailable":true}'
UNAVAILABLE_SKILL_LOAD = '{"loaded":false}'


def guarded_skill_result(row: Message) -> bool:
    host = (row.provider_data or {}).get("_matoloop", {})
    return row.role == "tool" and (
        isinstance(host.get("skillLoad"), dict) or isinstance(host.get("skillReferenceRead"), dict)
    )


def is_skill_copy_path(path: str) -> bool:
    parts = path.split("/", 4)
    if len(parts) != 5 or parts[0] != "skills":
        return False
    try:
        return all(str(UUID(part)) == part for part in parts[1:3])
    except ValueError:
        return False


def skill_instructions(skill: SkillDefinition) -> dict[str, str]:
    return {"description": skill.description, "instructions": skill.instructions}


async def prepare_skill_context(
    db: AsyncSession,
    records: list[Message],
    reference_ids: set[UUID] | None = None,
    *,
    run_id: UUID,
    user_id: UUID,
    root_files: RootFileService,
    state: RunSkillState,
    trust: TrustLevel,
    authorize: Callable[[ToolCall, PermissionRequest], Awaitable[PermissionDecision]],
    can_load: bool,
    can_read_skill_file: bool = True,
    reuse_history: bool,
    computer_id: UUID | None,
    draft_only: bool = False,
) -> dict[UUID, str]:
    """Only the latest load is active in chat. A draft can depend on an earlier authorized source."""
    replacements: dict[UUID, str] = {}
    origins: dict[tuple[str, str, str], SkillDefinition] = {}
    seen: set[UUID] = set()
    revisions: dict[UUID, tuple[UUID | None, str]] | None = None
    candidates = []
    reads = []
    for row in records:
        if row.role != "tool" or row.session_id != root_files.session_id or row.error_code:
            continue
        host = (row.provider_data or {}).get("_matoloop", {})
        if host.get("errorCode") or not isinstance(host.get("runId"), str) or not host["runId"]:
            continue
        if host.get("toolName") == "load_skill":
            candidates.append((row, host))
        elif (host.get("toolName") == "read_skill_file" and isinstance(host.get("skillReferenceRead"), dict)
              and (reference_ids is None or row.id in reference_ids)):
            reads.append((row, host))

    read_runs = {host["runId"] for _, host in reads} if draft_only else set()
    for row, host in reversed(candidates):
        if draft_only and reference_ids is not None and row.id not in reference_ids and host["runId"] not in read_runs:
            continue
        receipt = host.get("skillLoad")
        try:
            payload = json.loads(row.content)
            skill_id = UUID(payload["id"])
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
        if payload.get("loaded") is not True:
            continue
        replacements[row.id] = UNAVAILABLE_SKILL_LOAD
        if not isinstance(receipt, dict) or "ownerId" not in receipt or receipt.get("inactive"):
            continue
        if not draft_only and skill_id in seen:
            continue
        seen.add(skill_id)
        live = host["runId"] == str(run_id)
        skill = (state.active if live else state.catalog).get(skill_id)
        if (not can_load or not (live or reuse_history) or skill is None
                or (trust == TrustLevel.PUBLIC and row.trust_level != TrustLevel.PUBLIC.value)
                or not skill.revision or payload.get("revision") != skill.revision
                or receipt.get("ownerId") != (str(skill.owner_id) if skill.owner_id else None)):
            continue
        if payload.get("computerBasePath") is not None:
            # A working copy on an Agent is valid only during its owning run and binding.
            if not (live and computer_id is not None and skill.computer_id == computer_id
                    and skill.computer_path == payload["computerBasePath"]):
                payload["computerBasePath"] = None
        if revisions is None:
            effective, _ = await SkillService.effective_references(db, user_id)
            revisions = {ref.id: (owner, ref.revision) for ref, owner in effective}
        if revisions.get(skill_id) != (skill.owner_id, skill.revision):
            continue
        request = skill_load_permission(user_id, skill.name)
        load_args = state.load_arguments.get(skill_id) if live else None
        call = ToolCall("skill-context", "load_skill", load_args or {"skill_id": str(skill_id)})
        decision = await authorize(call, request)
        if decision != PermissionDecision.ALLOW:
            continue
        origins[(host["runId"], str(skill_id), skill.revision)] = skill
        if draft_only:
            # Validate the original receipt, including its trust and read provenance, without reactivating it.
            replacements[row.id] = ""
            continue
        payload["authorizedSkill"] = skill_instructions(skill)
        replacements[row.id] = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    for row, host in reads:
        replacements[row.id] = UNAVAILABLE_SKILL_REFERENCE
        if trust == TrustLevel.PUBLIC and row.trust_level != TrustLevel.PUBLIC.value:
            continue
        receipt = host["skillReferenceRead"]
        skill_id, revision = receipt.get("skillId"), receipt.get("revision")
        if (not can_read_skill_file or receipt.get("inactive")
                or not isinstance(skill_id, str) or not isinstance(revision, str)):
            continue
        skill = origins.get((host["runId"], skill_id, revision))
        if skill is not None:
            call = ToolCall(f"skill-reference:{row.id}", "read_skill_file", {"skill_id": skill_id})
            decision = await authorize(call, skill_load_permission(user_id, skill.name))
            if decision in {PermissionDecision.ALLOW, PermissionDecision.ASK}:
                replacements[row.id] = "" if draft_only else row.content
    return replacements
