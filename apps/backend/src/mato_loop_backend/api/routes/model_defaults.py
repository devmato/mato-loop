from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.group_access import group_access
from mato_loop_backend.models import UserAccount
from mato_loop_backend.providers.settings_service import (
    DEFAULT_MODEL_FIELDS,
    model_reference_available,
    without_retired_defaults,
)
from mato_loop_backend.security import require_user
from mato_loop_backend.sessions.service import SessionServiceError
from mato_loop_backend.sessions.templates import validate_chat_model
from mato_loop_backend.settings import (
    SettingsStore,
    load_effective_agent_profiles,
    load_effective_ai,
)
from mato_loop_backend.settings.models import (
    ModelDefaults,
    ModelDefaultsSettings,
    UserModelDefaultsSettings,
)
from mato_loop_backend.settings.session_profiles import ChatModelOverride

router = APIRouter(prefix="/model-defaults", dependencies=[Depends(require_user)])


@router.get("")
async def get_defaults(user: Annotated[UserAccount, Depends(require_user)], db: Annotated[AsyncSession, Depends(get_db_session)], scope: Literal["instance", "personal"] = "personal"):
    if scope == "instance" and not user.is_admin:
        raise ApiError(403, "auth.adminRequired")
    instance = await SettingsStore.load(db, ModelDefaultsSettings)
    configured = instance if scope == "instance" else await SettingsStore.load(db, UserModelDefaultsSettings, user_id=user.id)
    effective = await load_effective_ai(db, user.id, include_personal=scope == "personal")
    configured = without_retired_defaults(effective, configured)
    inherited = without_retired_defaults(effective, instance) if scope == "personal" else ModelDefaults()
    fields = set(ModelDefaults.model_fields)
    profiles = await load_effective_agent_profiles(db, user.id, include_personal=scope == "personal", include_integrations=scope == "personal")
    return {
        "personalSettingsEnabled": (await group_access(db, user.id)).allows("modelDefaults"),
        "configured": configured.model_dump(mode="json", by_alias=True, include=fields),
        "inherited": inherited.model_dump(mode="json", by_alias=True, include=fields),
        "effective": effective.model_dump(mode="json", by_alias=True, include=fields),
        "profiles": [{"id": str(profile.id), "name": profile.name} for profile in profiles.profiles if profile.enabled],
    }


def _keep_restricted_defaults(payload: ModelDefaults, stored: ModelDefaults, restricted: set[UUID]) -> ModelDefaults:
    # GET hides these choices. Restore them only after validating the submitted choices.
    paired = {
        "default_model_id": "reasoning_effort",
        "dreaming_model_id": "dreaming_reasoning_effort",
        "subagent_model_id": "subagent_inheritance",
    }
    result = payload.model_copy(deep=True)
    for field in DEFAULT_MODEL_FIELDS:
        if getattr(stored, field) not in restricted or getattr(payload, field) is not None:
            continue
        companion = paired.get(field)
        if companion and getattr(payload, companion) is not None:
            continue
        setattr(result, field, getattr(stored, field))
        if companion:
            setattr(result, companion, getattr(stored, companion))
    for key, choice in stored.profile_models.items():
        if choice.model_id in restricted:
            result.profile_models.setdefault(key, choice)
    for key, voice in stored.speech_generation_voices.items():
        if key in restricted:
            result.speech_generation_voices.setdefault(key, voice)
    try:
        # Merging two valid voice maps can exceed the document limit.
        return ModelDefaults.model_validate(result.model_dump())
    except ValidationError as exc:
        raise ApiError(422, "validation.invalid", field="speechGenerationVoices") from exc


@router.put("")
async def save_defaults(payload: ModelDefaults, user: Annotated[UserAccount, Depends(require_user)], db: Annotated[AsyncSession, Depends(get_db_session)], scope: Literal["instance", "personal"] = "personal"):
    if scope == "instance" and not user.is_admin:
        raise ApiError(403, "auth.adminRequired")
    if scope == "personal" and not (await group_access(db, user.id)).allows("modelDefaults"):
        raise ApiError(409, "modelDefaults.personalDisabled")
    instance = await SettingsStore.load(db, ModelDefaultsSettings, for_update=True)
    ai = await load_effective_ai(db, user.id, include_personal=scope == "personal")
    configured = instance if scope == "instance" else await SettingsStore.load(db, UserModelDefaultsSettings, user_id=user.id, for_update=True)
    for field, (alias, _) in DEFAULT_MODEL_FIELDS.items():
        value = getattr(payload, field)
        if value is not None and not model_reference_available(ai, field, value):
            raise ApiError(422, "provider.modelCapabilityUnavailable", field=alias)
    restricted = ai._restricted_model_ids if scope == "personal" else set()
    voices = payload.speech_generation_voices if "speech_generation_voices" in payload.model_fields_set else configured.speech_generation_voices
    for model_id, voice in voices.items():
        if "speech_generation_voices" not in payload.model_fields_set and model_id in restricted:
            continue
        speech_model = next((model for model in ai.models if model.id == model_id), None)
        if speech_model is None or not model_reference_available(ai, "speech_generation_model_id", model_id):
            raise ApiError(422, "provider.modelCapabilityUnavailable", field="speechGenerationVoices")
        if voice not in speech_model.discovery_metadata.get("speech_voices", []):
            raise ApiError(422, "validation.invalidChoice", field="speechGenerationVoices")
    try:
        inherited_model_id = instance.default_model_id if scope == "personal" else None
        validate_chat_model(ai, ChatModelOverride(model_id=payload.default_model_id, reasoning_effort=payload.reasoning_effort), inherited_model_id)
        choices = payload.profile_models if "profile_models" in payload.model_fields_set else configured.profile_models
        if choices:
            profiles = await load_effective_agent_profiles(db, user.id, include_personal=scope == "personal", include_integrations=scope == "personal")
            available = {profile.id for profile in profiles.profiles if profile.enabled}
            for profile_id, choice in choices.items():
                unchanged = choice == configured.profile_models.get(profile_id)
                if profile_id not in available:
                    if unchanged:
                        continue
                    raise ApiError(422, "agentProfile.selectedUnavailable", field="profileModels")
                inherited = instance.profile_models.get(profile_id) if scope == "personal" else None
                candidates = ((inherited.model_id if inherited else None), payload.default_model_id, inherited_model_id)
                profile_model_id = next((model_id for model_id in candidates if model_id is not None), None)
                validate_chat_model(ai, choice, profile_model_id, defer_unavailable=unchanged)
    except SessionServiceError as exc:
        raise ApiError(exc.status_code, exc.code, field=exc.field) from exc
    try:
        dreaming_model_id = payload.dreaming_model_id or (instance.dreaming_model_id if scope == "personal" else None) or payload.default_model_id or inherited_model_id
        validate_chat_model(ai, ChatModelOverride(reasoning_effort=payload.dreaming_reasoning_effort), dreaming_model_id)
    except SessionServiceError as exc:
        raise ApiError(exc.status_code, exc.code, field="dreamingReasoningEffort") from exc
    if scope == "instance" and payload.subagent_model_id is None and "subagent_inheritance" not in payload.model_fields_set:
        payload.subagent_inheritance = instance.subagent_inheritance or "session"
    merged = _keep_restricted_defaults(payload, configured, restricted) if restricted else payload
    for field in ModelDefaults.model_fields:
        if field in {"profile_models", "speech_generation_voices"} and field not in payload.model_fields_set:
            continue
        setattr(configured, field, getattr(merged, field))
    await SettingsStore.save(db, configured, user_id=user.id if scope == "personal" else None)
    await db.commit()
    return await get_defaults(user, db, scope)
