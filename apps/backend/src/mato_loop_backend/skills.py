from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Literal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.models.account import UserAccount
from mato_loop_backend.settings import (
    DEFAULT_SKILLS,
    InstanceSkillsSettings,
    SettingsStore,
    SkillDefinition,
    SkillsSettings,
)
from mato_loop_backend.settings.effective import personal_skills_allowed
from mato_loop_backend.settings.models import SkillReference
from mato_loop_backend.skill_packages import (
    SkillError,
    SkillFile,
    SkillPackage,
    bundled_file_hashes,
    parse_skill_md,
    skill_md,
    skill_path,
)
from mato_loop_backend.skill_storage import SkillStorage

SkillScope = Literal["instance", "personal"]


@dataclass(slots=True)
class RunSkillState:
    catalog: dict[UUID, SkillDefinition] = field(default_factory=dict)
    active: dict[UUID, SkillDefinition] = field(default_factory=dict)
    load_arguments: dict[UUID, dict] = field(default_factory=dict)

    @classmethod
    def from_skills(cls, skills: list[SkillDefinition]) -> RunSkillState:
        return cls({skill.id: skill.model_copy(deep=True) for skill in skills if skill.enabled})


def default_package(skill_id: UUID) -> SkillPackage:
    skill = DEFAULT_SKILLS[skill_id]
    return SkillPackage({"SKILL.md": SkillFile(skill_md(skill.name, skill.description, skill.instructions))})


def definition(reference: SkillReference, owner_id: UUID | None, package: SkillPackage) -> SkillDefinition:
    metadata, instructions = parse_skill_md(package.files["SKILL.md"].content)
    return SkillDefinition(
        id=reference.id, name=metadata["name"], description=metadata["description"],
        instructions=instructions, enabled=reference.enabled, owner_id=owner_id,
        document=package.files["SKILL.md"].content.decode("utf-8-sig"),
        revision=package.revision, resource_paths=sorted(package.files),
    )


class SkillService:
    @staticmethod
    async def require_write(db: AsyncSession, user_id: UUID, scope: SkillScope) -> None:
        if scope == "instance":
            user = await db.scalar(select(UserAccount).where(UserAccount.id == user_id).with_for_update().execution_options(populate_existing=True))
            if user is None or not user.is_active or not user.is_admin:
                raise SkillError("auth.adminRequired")
        elif not await personal_skills_allowed(db, user_id, for_update=True):
            raise SkillError("skill.personalDisabled")

    @staticmethod
    async def _load_scoped(db: AsyncSession, user_id: UUID, scope: SkillScope, *, for_update: bool = False) -> tuple[SkillsSettings | InstanceSkillsSettings, UUID | None]:
        if for_update:
            await SkillService.require_write(db, user_id, scope)
        owner_id = user_id if scope == "personal" else None
        settings = await SettingsStore.load(db, SkillsSettings if owner_id else InstanceSkillsSettings, user_id=owner_id, for_update=for_update)
        return settings, owner_id

    @staticmethod
    async def _definition(reference: SkillReference, owner_id: UUID | None) -> SkillDefinition:
        package = await asyncio.to_thread(SkillStorage().read, owner_id, reference.id, reference.revision, reference.name)
        return definition(reference, owner_id, package)

    @staticmethod
    async def list_scoped(db: AsyncSession, user_id: UUID, scope: SkillScope) -> list[SkillDefinition]:
        settings, owner_id = await SkillService._load_scoped(db, user_id, scope)
        skills = [await SkillService._definition(item, owner_id) for item in settings.skills]
        if isinstance(settings, SkillsSettings):
            existing = {item.id for item in skills}
            instance = await SettingsStore.load(db, InstanceSkillsSettings)
            skills = [await SkillService._definition(settings.inherited(item), None) for item in instance.skills
                      if item.id in DEFAULT_SKILLS and item.id not in existing] + skills
        return skills

    @staticmethod
    async def effective_references(db: AsyncSession, user_id: UUID) -> tuple[list[tuple[SkillReference, UUID | None]], bool]:
        instance = await SettingsStore.load_optional(db, InstanceSkillsSettings) or InstanceSkillsSettings()
        allowed = await personal_skills_allowed(db, user_id)
        personal = await SettingsStore.load(db, SkillsSettings, user_id=user_id) if allowed else SkillsSettings()
        overrides = {skill.id for skill in personal.skills}
        references = [(personal.inherited(item), None) for item in instance.skills if item.id not in overrides]
        references.extend((item, user_id) for item in personal.skills)
        return [(item, owner_id) for item, owner_id in references if item.enabled], allowed

    @staticmethod
    async def list(db: AsyncSession, user_id: UUID) -> list[SkillDefinition]:
        references, allowed = await SkillService.effective_references(db, user_id)
        skills = [await SkillService._definition(item, owner_id) for item, owner_id in references]
        user = await db.get(UserAccount, user_id)
        for skill in skills:
            skill.editable = bool(isinstance(user, UserAccount) and user.is_admin) if skill.owner_id is None else allowed
            if allowed and skill.id in DEFAULT_SKILLS:
                skill.editable = True
        return skills

    @staticmethod
    async def package(skill: SkillDefinition) -> SkillPackage:
        return await asyncio.to_thread(SkillStorage().read, skill.owner_id, skill.id, skill.revision, skill.name)

    @staticmethod
    async def read_text(skill: SkillDefinition, path: str, offset: int, limit: int) -> dict:
        path = skill_path(path)
        if path not in skill.resource_paths:
            raise SkillError("file.pathNotFound")
        entry = (await SkillService.package(skill)).files.get(path)
        if entry is None:
            raise SkillError("file.pathNotFound")
        try:
            text = entry.content.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise SkillError("file.unsupportedType") from exc
        if "\x00" in text:
            raise SkillError("file.unsupportedType")
        lines = text.splitlines()
        end = offset - 1 + limit
        excerpts = []
        characters = 0
        for line in lines[offset - 1:end]:
            excerpt = line[:2000] + ("…" if len(line) > 2000 else "")
            if characters + len(excerpt) > 16_000:
                break
            excerpts.append(excerpt)
            characters += len(excerpt) + 1
        next_offset = offset + len(excerpts)
        return {"path": path, "offset": offset, "text": "\n".join(excerpts),
                "nextOffset": next_offset if next_offset <= len(lines) else None}

    @staticmethod
    async def get(db: AsyncSession, user_id: UUID, skill_id: UUID, scope: SkillScope) -> SkillDefinition:
        skill = next((item for item in await SkillService.list_scoped(db, user_id, scope) if item.id == skill_id), None)
        if skill is None:
            raise SkillError("skill.notFound")
        return skill

    @staticmethod
    async def save_package(
        db: AsyncSession, user_id: UUID, skill_id: UUID, package: SkillPackage, *,
        scope: SkillScope = "personal", create: bool = False, expected_revision: str | None = None,
    ) -> SkillDefinition:
        settings, owner_id = await SkillService._load_scoped(db, user_id, scope, for_update=True)
        current = next((item for item in settings.skills if item.id == skill_id), None)
        if isinstance(settings, SkillsSettings) and skill_id in DEFAULT_SKILLS:
            base = await SkillService._default_base(db, skill_id)
            if not create and expected_revision == (current or base).revision and package.revision == base.revision:
                if current is None:
                    return await SkillService._definition(settings.inherited(base), None)
                return await SkillService._use_default(db, user_id, settings, base, current.enabled)
            current = current or settings.inherited(base)
        if create and current is not None:
            raise SkillError("skill.duplicate")
        if not create and current is None:
            raise SkillError("skill.notFound")
        if current is not None and expected_revision != current.revision:
            raise SkillError("skill.changed")
        if any(item.id != skill_id and item.name == package.name for item in settings.skills):
            raise SkillError("skill.duplicate")
        if create and sum(item.id not in DEFAULT_SKILLS for item in settings.skills) >= 20:
            raise SkillError("skill.limitReached")
        revision = await asyncio.to_thread(SkillStorage().publish, owner_id, skill_id, package)
        replacement = SkillReference(
            id=skill_id, name=package.name, revision=revision, enabled=current.enabled if current else True,
            bundled_files=(bundled_file_hashes(package) if skill_id in DEFAULT_SKILLS and package == default_package(skill_id)
                           else current.bundled_files if current else {}),
        )
        settings.skills = [replacement if item.id == skill_id else item for item in settings.skills]
        if not any(item.id == skill_id for item in settings.skills):
            settings.skills.append(replacement)
        if isinstance(settings, SkillsSettings):
            settings.default_enabled.pop(skill_id, None)
        await SettingsStore.save(db, settings, user_id=owner_id)
        return definition(replacement, owner_id, package)

    @staticmethod
    async def delete(db: AsyncSession, user_id: UUID, skill_id: UUID, scope: SkillScope = "personal") -> None:
        if skill_id in DEFAULT_SKILLS:
            raise SkillError("skill.defaultProtected")
        settings, owner_id = await SkillService._load_scoped(db, user_id, scope, for_update=True)
        if not any(item.id == skill_id for item in settings.skills):
            raise SkillError("skill.notFound")
        settings.skills = [item for item in settings.skills if item.id != skill_id]
        await SettingsStore.save(db, settings, user_id=owner_id)

    @staticmethod
    async def set_enabled(db: AsyncSession, user_id: UUID, skill_id: UUID, enabled: bool, scope: SkillScope = "personal") -> SkillDefinition:
        settings, owner_id = await SkillService._load_scoped(db, user_id, scope, for_update=True)
        current = next((item for item in settings.skills if item.id == skill_id), None)
        if current is None and isinstance(settings, SkillsSettings) and skill_id in DEFAULT_SKILLS:
            base = await SkillService._default_base(db, skill_id)
            return await SkillService._use_default(db, user_id, settings, base, enabled)
        if current is None:
            raise SkillError("skill.notFound")
        current.enabled = enabled
        await SettingsStore.save(db, settings, user_id=owner_id)
        return await SkillService._definition(current, owner_id)

    @staticmethod
    async def reset(db: AsyncSession, user_id: UUID, skill_id: UUID, scope: SkillScope = "personal",
                    *, expected_revision: str | None = None) -> SkillDefinition:
        if skill_id not in DEFAULT_SKILLS:
            raise SkillError("skill.notFound")
        if scope == "personal":
            settings, _ = await SkillService._load_scoped(db, user_id, scope, for_update=True)
            base = await SkillService._default_base(db, skill_id)
            current = next((item for item in settings.skills if item.id == skill_id), settings.inherited(base))
            if expected_revision is not None and current.revision != expected_revision:
                raise SkillError("skill.changed")
            return await SkillService._use_default(db, user_id, settings, base, current.enabled)
        current = await SkillService.get(db, user_id, skill_id, scope)
        return await SkillService.save_package(db, user_id, skill_id, default_package(skill_id), scope=scope,
                                               expected_revision=expected_revision or current.revision)

    @staticmethod
    async def _use_default(db: AsyncSession, user_id: UUID, settings: SkillsSettings,
                           base: SkillReference, enabled: bool) -> SkillDefinition:
        settings.skills = [item for item in settings.skills if item.id != base.id]
        settings.default_enabled[base.id] = enabled
        await SettingsStore.save(db, settings, user_id=user_id)
        return await SkillService._definition(settings.inherited(base), None)

    @staticmethod
    async def _default_base(db: AsyncSession, skill_id: UUID) -> SkillReference:
        instance = await SettingsStore.load(db, InstanceSkillsSettings)
        return next(item for item in instance.skills if item.id == skill_id)
