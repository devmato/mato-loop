from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.agent.background_compaction import background_compactions
from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.diagnostics.service import prune_diagnostic_events
from mato_loop_backend.execution.lifecycle import disconnect_disabled
from mato_loop_backend.execution.maintenance import schedule_auto_updates
from mato_loop_backend.execution.provisioning import launcher_status, reconcile
from mato_loop_backend.public_url import resolve_public_base_url
from mato_loop_backend.security import require_admin
from mato_loop_backend.settings import GeneralSettings, SettingsStore

router = APIRouter(prefix="/general-settings", dependencies=[Depends(require_admin)])
_EDITABLE = {
    "public_base_url", "model_trust_enabled", "public_model_switch", "session_trust_on_switch",
    "hide_session_trust", "agent_auto_update_enabled", "integrated_computer_enabled",
    "integrated_computer_idle_minutes", "personal_computers_allowed", "background_compaction_enabled",
    "warn_chat_interactive_preview", "warn_file_html_preview", "debug_storage_budget_mb",
}


class GeneralSettingsUpdate(GeneralSettings):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


def _payload(settings: GeneralSettings, request: Request) -> dict:
    try:
        effective, source = resolve_public_base_url(settings.public_base_url, request)
    except ValueError as exc:
        raise ApiError(422, "settings.publicUrlInvalid") from exc
    return {
        **settings.model_dump(include=_EDITABLE, by_alias=True),
        "effectivePublicBaseUrl": effective,
        "publicUrlSource": source,
        "integratedComputerStatus": launcher_status(),
    }


@router.get("")
async def get_general_settings(
    request: Request, db: Annotated[AsyncSession, Depends(get_db_session)]
):
    return _payload(
        await SettingsStore.load(db, GeneralSettings),
        request,
    )


@router.put("")
async def update_general_settings(
    payload: GeneralSettingsUpdate, request: Request, db: Annotated[AsyncSession, Depends(get_db_session)]
):
    settings = await SettingsStore.load(db, GeneralSettings, for_update=True)
    submitted = payload.model_dump(include=_EDITABLE, exclude_unset=True)
    changes = {key: value for key, value in submitted.items() if getattr(settings, key) != value}
    if changes.get("integrated_computer_enabled") and launcher_status() != "online":
        raise ApiError(409, "executionAgent.integratedOffline")
    if changes.get("background_compaction_enabled") is False:
        await background_compactions.clear(db)
    if "debug_storage_budget_mb" in changes and payload.debug_storage_budget_mb < settings.debug_storage_budget_mb:
        await prune_diagnostic_events(db, payload.debug_storage_budget_bytes)
    for key, value in changes.items():
        setattr(settings, key, value)
    result = _payload(settings, request)
    await SettingsStore.save(db, settings)
    await db.commit()
    if changes.get("integrated_computer_enabled") is False or changes.get("personal_computers_allowed") is False:
        await disconnect_disabled(settings)
    if "integrated_computer_enabled" in changes or "integrated_computer_idle_minutes" in changes:
        await reconcile()
    if "background_compaction_enabled" in payload.model_fields_set:
        background_compactions.set_enabled(settings.background_compaction_enabled)
    if "agent_auto_update_enabled" in changes:
        schedule_auto_updates()
    return result
