from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.group_access import group_access, require_group_permission
from mato_loop_backend.models import UserAccount
from mato_loop_backend.providers.settings_service import retired_model
from mato_loop_backend.security import require_user
from mato_loop_backend.sessions.service import SessionServiceError
from mato_loop_backend.sessions.templates import (
    available_templates,
    validate_chat_model,
    validate_session_profile,
    without_retired_agent_models,
)
from mato_loop_backend.settings import SettingsStore, load_effective_ai
from mato_loop_backend.settings.session_profiles import (
    DEFAULT_TEMPLATE_ID,
    SessionTemplate,
    SessionTemplatesSettings,
    UserSessionTemplatesSettings,
)

router = APIRouter(prefix="/session-templates", dependencies=[Depends(require_user)])
Scope = Literal["instance", "personal"]


async def load_scoped(db, user, scope, *, for_update=False):
    if scope == "instance":
        if not user.is_admin:
            raise ApiError(403, "auth.adminRequired")
        return await SettingsStore.load(db, SessionTemplatesSettings, for_update=for_update), None
    await require_group_permission(db, user.id, "sessionTemplates")
    if for_update:
        # Serialize personal ID checks with instance template changes.
        await SettingsStore.load(db, SessionTemplatesSettings, for_update=True)
    return await SettingsStore.load(db, UserSessionTemplatesSettings, user_id=user.id, for_update=for_update), user.id


@router.get("")
async def list_templates(user: Annotated[UserAccount, Depends(require_user)], db: Annotated[AsyncSession, Depends(get_db_session)], scope: Scope | None = None):
    if scope is None:
        access = await group_access(db, user.id)
        entries = await available_templates(db, user.id, access=access)
        personal_enabled = access.allows("sessionTemplates")
    else:
        settings, _ = await load_scoped(db, user, scope)
        entries = [(item, scope) for item in settings.templates]
        personal_enabled = True  # Scoped reads require the permission or admin membership.
    ai = await load_effective_ai(db, user.id, include_personal=scope != "instance")
    templates = []
    for item, owner in entries:
        item = without_retired_agent_models(ai, item)
        if item.model_id is not None and retired_model(ai, item.model_id):
            item.model_id = item.reasoning_effort = None
        templates.append({
            **item.model_dump(mode="json", by_alias=True),
            "name": "Allgemein" if item.id == DEFAULT_TEMPLATE_ID and item.name == "Default" else item.name,
            "scope": owner,
        })
    return {"templates": templates, "personalSettingsEnabled": personal_enabled, "defaultTemplateId": str(DEFAULT_TEMPLATE_ID)}


@router.put("/{template_id}")
async def save_template(template_id: UUID, payload: SessionTemplate, user: Annotated[UserAccount, Depends(require_user)], db: Annotated[AsyncSession, Depends(get_db_session)], scope: Scope = "personal"):
    settings, owner_id = await load_scoped(db, user, scope, for_update=True)
    if payload.id != template_id:
        raise ApiError(422, "validation.invalidChoice", field="id")
    try:
        ai = await validate_session_profile(db, user.id, payload, instance=scope == "instance", model_id=payload.model_id)
        validate_chat_model(ai, payload)
    except SessionServiceError as exc:
        raise ApiError(exc.status_code, exc.code, field=exc.field) from exc
    payload.name = payload.name.strip()
    if not payload.name:
        raise ApiError(422, "validation.required", field="name")
    if any(item.id != template_id and item.name.casefold() == payload.name.casefold() for item in settings.templates):
        raise ApiError(409, "sessionTemplate.duplicate")
    index = next((i for i, item in enumerate(settings.templates) if item.id == template_id), None)
    if index is None:
        if len(settings.templates) >= 100:
            raise ApiError(409, "sessionTemplate.limitReached")
        if scope == "personal" and any(item.id == template_id for item in (await SettingsStore.load(db, SessionTemplatesSettings)).templates):
            raise ApiError(422, "validation.invalidChoice", field="id")
        settings.templates.append(payload)
    else:
        settings.templates[index] = payload
    await SettingsStore.save(db, settings, user_id=owner_id)
    await db.commit()
    return await list_templates(user, db, scope)


@router.delete("/{template_id}")
async def delete_template(template_id: UUID, user: Annotated[UserAccount, Depends(require_user)], db: Annotated[AsyncSession, Depends(get_db_session)], scope: Scope = "personal"):
    settings, owner_id = await load_scoped(db, user, scope, for_update=True)
    if scope == "instance" and template_id == DEFAULT_TEMPLATE_ID:
        raise ApiError(409, "sessionTemplate.defaultProtected")
    item = next((item for item in settings.templates if item.id == template_id), None)
    if item is None:
        raise ApiError(404, "sessionTemplate.notFound")
    settings.templates.remove(item)
    await SettingsStore.save(db, settings, user_id=owner_id)
    await db.commit()
    return await list_templates(user, db, scope)
