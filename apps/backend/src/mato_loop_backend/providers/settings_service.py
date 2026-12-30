from __future__ import annotations

from collections.abc import Awaitable, Callable, Set
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import case, cast, or_, select, update
from sqlalchemy.dialects.postgresql import JSONPATH
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.models import Automation, ChatSession, Credential, UserAccount
from mato_loop_backend.providers.adapters import PROVIDER_ADAPTERS, supports_native_media
from mato_loop_backend.providers.adaptive_config import (
    AdaptiveRoutes,
    direct_chat_target,
    model_enabled,
    resolve_bindings,
    resolve_targets,
)
from mato_loop_backend.providers.base import ProviderError
from mato_loop_backend.providers.media import media_model_available
from mato_loop_backend.providers.minimax.models import (
    MEDIA_MODELS,
    is_minimax,
    same_account_endpoint,
)
from mato_loop_backend.providers.openai_compatible import DiscoveredModel
from mato_loop_backend.providers.realtime.settings import (
    ADAPTER_TYPES,
    INTERNAL_ADAPTER_TYPE,
    InternalVoiceConfig,
    is_openai_voice_provider,
    openai_realtime_id,
    realtime_models,
    resolve_internal_stack,
    supports_realtime,
    unsupported_voice_id,
)
from mato_loop_backend.security import scoped_credentials
from mato_loop_backend.settings import (
    AiProviderSettings,
    SettingsStore,
    UserAiSettings,
)
from mato_loop_backend.settings.models import (
    AiSettingsBase,
    LlmProviderConfig,
    MemoryPolicy,
    ModelAvailability,
    ModelCapability,
    ModelConfig,
    ModelDefaults,
    ModelDefaultsSettings,
    ModelInputModality,
    ModelOrigin,
    TrustLevel,
    UserModelDefaultsSettings,
    effective_model_trust,
)
from mato_loop_backend.settings.session_profiles import (
    SessionTemplatesSettings,
    UserSessionTemplatesSettings,
)

if TYPE_CHECKING:
    from mato_loop_backend.group_access import GroupAccess

SettingsApiScope = Literal["instance", "personal"]
AiSettingsDocument = AiProviderSettings | UserAiSettings
CredentialLoader = Callable[..., Awaitable[Credential | None]]
CredentialStore = Callable[..., Awaitable[Credential]]
CredentialDelete = Callable[..., Awaitable[bool]]
ScopedSettingsLoader = Callable[
    [bool], Awaitable[tuple[AiSettingsDocument, UUID | None]]
]
ModelDiscovery = Callable[..., Awaitable[list[DiscoveredModel]]]

DEFAULT_MODEL_FIELDS: dict[str, tuple[str, ModelCapability]] = {
    "realtime_model_id": ("realtimeModelId", ModelCapability.REALTIME_AUDIO),
    "default_model_id": ("defaultModelId", ModelCapability.CHAT),
    "subagent_model_id": ("subagentModelId", ModelCapability.CHAT),
    "compaction_model_id": ("compactionModelId", ModelCapability.CHAT),
    "title_generation_model_id": ("titleGenerationModelId", ModelCapability.CHAT),
    "dreaming_model_id": ("dreamingModelId", ModelCapability.CHAT),
    "vision_model_id": ("visionModelId", ModelCapability.CHAT),
    "video_model_id": ("videoModelId", ModelCapability.CHAT),
    "video_generation_model_id": ("videoGenerationModelId", ModelCapability.VIDEO_GENERATION),
    "audio_analysis_model_id": ("audioAnalysisModelId", ModelCapability.CHAT),
    "image_generation_model_id": (
        "imageGenerationModelId",
        ModelCapability.IMAGE_GENERATION,
    ),
    "image_editing_model_id": (
        "imageEditingModelId",
        ModelCapability.IMAGE_EDITING,
    ),
    "speech_generation_model_id": (
        "speechGenerationModelId",
        ModelCapability.SPEECH_GENERATION,
    ),
    "audio_generation_model_id": (
        "audioGenerationModelId",
        ModelCapability.AUDIO_GENERATION,
    ),
    "audio_transcription_model_id": (
        "audioTranscriptionModelId",
        ModelCapability.AUDIO_TRANSCRIPTION,
    ),
}


class ProviderSettingsError(Exception):
    def __init__(self, code: str, *, field: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.field = field


class ProviderDiscoveryError(Exception):
    pass


def provider(settings: AiSettingsBase, provider_id: UUID) -> LlmProviderConfig:
    value = next((item for item in settings.providers if item.id == provider_id), None)
    if value is None:
        raise ProviderSettingsError("provider.notFound")
    return value


def model(settings: AiSettingsBase, model_id: UUID) -> ModelConfig:
    value = next((item for item in settings.models if item.id == model_id), None)
    if value is None:
        raise ProviderSettingsError("provider.modelMissing")
    return value


def available_model(
    settings: AiSettingsBase,
    model_id: UUID | None,
    capability: ModelCapability | None = None,
) -> ModelConfig | None:
    value = next((item for item in settings.models if item.id == model_id), None)
    owner = (
        next((item for item in settings.providers if item.id == value.provider_id), None)
        if value
        else None
    )
    if (
        value is None
        or owner is None
        or not model_enabled(owner, value)
        or (capability is not None and capability not in value.capabilities)
    ):
        return None
    if owner.adapter_type == "adaptive":
        try:
            resolve_targets(settings, owner, value)
        except ValueError:
            return None
    return value


def video_analysis_model_available(settings: AiSettingsBase, model_id: UUID) -> bool:
    value = available_model(settings, model_id, ModelCapability.CHAT)
    if value is None:
        return False
    if value.supports_image_input:
        return True
    owner = provider(settings, value.provider_id)
    return supports_native_media(owner, value, ModelInputModality.VIDEO)


def model_reference_available(
    settings: AiSettingsBase, field: str, model_id: UUID
) -> bool:
    capability = DEFAULT_MODEL_FIELDS[field][1]
    value = available_model(settings, model_id, capability)
    if value is None:
        return False
    owner = provider(settings, value.provider_id)
    if field == "subagent_model_id":
        return value.supports_tools and (
            owner.adapter_type == "adaptive" or direct_chat_target(owner, value)
        )
    return bool(
        (field == "default_model_id" or owner.adapter_type != "adaptive")
        and not (
            field
            in {"default_model_id", "dreaming_model_id"}
            and not value.supports_tools
        )
        and not (
            field == "vision_model_id" and not value.supports_image_input
        )
        and not (
            field == "video_model_id"
            and not video_analysis_model_available(settings, model_id)
        )
        and not (
            field == "audio_analysis_model_id"
            and not supports_native_media(owner, value, ModelInputModality.AUDIO)
        )
        and not (
            capability not in {ModelCapability.CHAT, ModelCapability.REALTIME_AUDIO}
            and not media_model_available(settings, capability, model_id)
        )
        and (
            capability != ModelCapability.REALTIME_AUDIO
            or any(realtime_models(settings, model_id))
        )
    )


def retired_model(settings: AiSettingsBase, model_id: UUID) -> bool:
    return not any(
        item.id == model_id and item.enabled and item.availability != ModelAvailability.MISSING
        for item in settings.models
    )


def without_retired_defaults[Defaults: ModelDefaults](settings: AiSettingsBase, defaults: Defaults) -> Defaults:
    result = defaults.model_copy(deep=True)
    for field in DEFAULT_MODEL_FIELDS:
        value = getattr(result, field)
        if value is not None and retired_model(settings, value):
            setattr(result, field, None)
            if field == "default_model_id":
                result.reasoning_effort = None
            elif field == "dreaming_model_id":
                result.dreaming_reasoning_effort = None
    result.profile_models = {
        key: choice for key, choice in result.profile_models.items()
        if choice.model_id is None or not retired_model(settings, choice.model_id)
    }
    result.speech_generation_voices = {
        key: value for key, value in result.speech_generation_voices.items()
        if not retired_model(settings, key)
    }
    return result


def _ensure_unique_model_id(
    settings: AiSettingsBase,
    *,
    provider_id: UUID,
    model_id: str,
    exclude_id: UUID | None = None,
) -> None:
    if any(
        item.provider_id == provider_id
        and item.model_id == model_id
        and item.id != exclude_id
        for item in settings.models
    ):
        raise ProviderSettingsError("provider.modelIdConflict", field="modelId")


def _discovered_context_window(metadata: dict[str, Any], adapter_type: str) -> int | None:
    keys = ("max_context_window",) if adapter_type == "openai-codex" else (
        "context_length", "max_context_window", "max_model_len", "context_window",
    )
    for key in keys:
        value = metadata.get(key)
        if type(value) is int and 2 <= value <= 10_000_000:
            return value
    return None


async def clear_invalid_model_defaults(
    db: AsyncSession,
    settings: AiSettingsDocument,
    owner_id: UUID | None,
    candidate_ids: set[UUID],
    *,
    private_candidates: Set[UUID] = frozenset(),
) -> None:
    if not candidate_ids:
        return

    retired_ids = {model_id for model_id in candidate_ids if retired_model(settings, model_id)}
    owners = [owner_id] if owner_id else [None, *await SettingsStore.list_user_scopes(db, UserModelDefaultsSettings)]
    for user_id in owners:
        document = await SettingsStore.load_optional(db, UserModelDefaultsSettings if user_id else ModelDefaultsSettings, user_id=user_id, for_update=True)
        if document is None:
            continue
        changed = False
        for field in DEFAULT_MODEL_FIELDS:
            value = getattr(document, field)
            if field in {"default_model_id", "subagent_model_id"} and value not in retired_ids:
                continue
            if value not in candidate_ids:
                continue
            # A personal stack can reference shared models.
            inventory = await _reference_inventory(db, settings, owner_id) if field == "realtime_model_id" else settings
            if not model_reference_available(inventory, field, value):
                setattr(document, field, None)
                if field == "default_model_id":
                    document.reasoning_effort = None
                elif field == "dreaming_model_id":
                    document.dreaming_reasoning_effort = None
                changed = True
        for profile_id, choice in list(document.profile_models.items()):
            if choice.model_id in retired_ids:
                del document.profile_models[profile_id]
                changed = True
        for model_id, voice in list(document.speech_generation_voices.items()):
            if model_id not in candidate_ids:
                continue
            speech_model = next((item for item in settings.models if item.id == model_id), None)
            if (
                not model_reference_available(settings, "speech_generation_model_id", model_id)
                or speech_model is None
                or voice not in speech_model.discovery_metadata.get("speech_voices", [])
            ):
                del document.speech_generation_voices[model_id]
                changed = True
        if changed:
            await SettingsStore.save(db, document, user_id=user_id)

    if not retired_ids:
        return
    owners = [owner_id] if owner_id else [None, *await SettingsStore.list_user_scopes(db, UserSessionTemplatesSettings)]
    for user_id in owners:
        kind = UserSessionTemplatesSettings if user_id else SessionTemplatesSettings
        templates = await SettingsStore.load_optional(db, kind, user_id=user_id, for_update=True)
        if templates is None:
            continue
        changed = False
        for template in templates.templates:
            if template.model_id in retired_ids:
                template.model_id = template.reasoning_effort = None
                changed = True
            for profile_id, choice in list(template.agent_models.items()):
                if choice.model_id in retired_ids:
                    del template.agent_models[profile_id]
                    changed = True
        if changed:
            await SettingsStore.save(db, templates, user_id=user_id)

    # Keep historical run bindings intact; only future session and automation choices change.
    retired_strings = {str(model_id) for model_id in retired_ids}
    private_retired = private_candidates & retired_ids
    private_retired_strings = {str(model_id) for model_id in private_retired}
    sessions = select(ChatSession).where(or_(
        ChatSession.model_config_id.in_(retired_ids),
        *(ChatSession.session_profile.path_exists(cast(
            f'$.agent_models.* ? (@.model_id == "{model_id}")', JSONPATH,
        )) for model_id in sorted(retired_ids)),
    ))
    automations = update(Automation).where(Automation.model_id.in_(retired_ids))
    if owner_id is not None:
        sessions = sessions.where(ChatSession.user_id == owner_id)
        automations = automations.where(Automation.user_id == owner_id)
    for session in (await db.scalars(sessions.order_by(ChatSession.id).with_for_update().execution_options(populate_existing=True))).all():
        data = session.session_profile or {}
        needs_selection = set(data.get("model_reselection_agent_ids", []))
        if session.model_config_id in private_retired and session.agent_profile_id is not None:
            needs_selection.add(str(session.agent_profile_id))
        if session.model_config_id in retired_ids:
            session.model_config_id = None
            session.reasoning_effort = None
        choices = data.get("agent_models", {})
        remaining = {key: value for key, value in choices.items() if value.get("model_id") not in retired_strings}
        if len(remaining) != len(choices):
            needs_selection.update(
                key for key in choices.keys() - remaining.keys()
                if session.trust_level == TrustLevel.PRIVATE or choices[key].get("model_id") in private_retired_strings
            )
        if len(remaining) != len(choices) or needs_selection != set(data.get("model_reselection_agent_ids", [])):
            session.session_profile = {
                **data, "agent_models": remaining,
                **({"model_reselection_agent_ids": sorted(needs_selection)} if needs_selection else {}),
            }
    # A scheduler cannot consent to switching a private automation to a public
    # session model. Require the owner to review it before enabling it again.
    await db.execute(automations.values(
        model_id=None, revision=Automation.revision + 1,
        **({
            "enabled": case((Automation.model_id.in_(private_retired), False), else_=Automation.enabled),
            "model_reselection_required": Automation.model_reselection_required | Automation.model_id.in_(private_retired),
        } if private_retired else {}),
    ))


def private_models(settings: AiSettingsBase, candidates: set[UUID]) -> set[UUID]:
    providers = {item.id: item for item in settings.providers}
    # A retired virtual model may have routed private work, even in a mixed configuration.
    return {item.id for item in settings.models if item.id in candidates
            and item.provider_id in providers and (providers[item.provider_id].adapter_type == "adaptive"
            or effective_model_trust(providers[item.provider_id], item) == TrustLevel.PRIVATE)}


def permitted_inventory(settings: AiProviderSettings, access: GroupAccess) -> AiProviderSettings:
    providers = [item for item in settings.providers if access.permits("providers", item.id)]
    provider_ids = {item.id for item in providers}
    return settings.model_copy(update={
        "providers": providers,
        "models": [model for model in settings.models if model.provider_id in provider_ids],
    })


async def _reference_inventory(db: AsyncSession, settings: AiSettingsDocument, owner_id: UUID | None) -> AiSettingsBase:
    from mato_loop_backend.group_access import group_access

    if not isinstance(settings, UserAiSettings):
        return settings
    if owner_id is None:
        raise ProviderSettingsError("auth.notAuthenticated")
    shared = permitted_inventory(await SettingsStore.load(db, AiProviderSettings), await group_access(db, owner_id))
    personal_ids = {item.id for item in settings.providers}
    return AiSettingsBase(
        providers=[*shared.providers, *settings.providers],
        models=[*shared.models, *(item for item in settings.models if item.provider_id in personal_ids)],
    )


async def _validate_adaptive(
    db: AsyncSession, settings: AiSettingsDocument, owner: LlmProviderConfig,
    *, values: dict[str, Any],
) -> None:
    if owner.adapter_type != "adaptive":
        if "config" in values:
            raise ProviderSettingsError("provider.configurationInvalid", field="config")
        capabilities = values.get("capabilities", set())
        if ModelCapability.DECISION in capabilities and (
            owner.adapter_type not in {"lemonade", "openai-compatible"}
            or owner.config.get("api_type") == "messages"
            or capabilities != {ModelCapability.DECISION}
        ):
            raise ProviderSettingsError("provider.modelCapabilityUnavailable", field="capabilities")
        return
    inventory = await _reference_inventory(db, settings, owner.owner_id)
    try:
        if values.keys() - {"model_id", "name", "config"}:
            raise ValueError("Adaptive model runtime settings are derived from direct targets")
        routes = AdaptiveRoutes.model_validate(values.get("config"))
        resolve_bindings(inventory, owner, routes)
    except ValueError as exc:
        raise ProviderSettingsError("provider.configurationInvalid", field="config") from exc


def _validate_realtime_model(owner: LlmProviderConfig, value: ModelConfig) -> None:
    if owner.adapter_type not in ADAPTER_TYPES and ModelCapability.REALTIME_AUDIO not in value.capabilities:
        return
    if not supports_realtime(owner, value):
        raise ProviderSettingsError("provider.modelCapabilityUnavailable", field="capabilities")
    value.supports_streaming = value.supports_parallel_tool_calls = False


class ProviderSettingsService:
    @staticmethod
    async def load_scoped(
        db: AsyncSession,
        scope: SettingsApiScope,
        user: UserAccount | None,
        *,
        for_update: bool = False,
    ) -> tuple[AiSettingsDocument, UUID | None]:
        from mato_loop_backend.group_access import group_access

        if scope == "instance":
            if user is not None and not getattr(user, "is_admin", False):
                raise ProviderSettingsError("auth.adminRequired")
            return await SettingsStore.load(db, AiProviderSettings, for_update=for_update), None
        if user is None:
            raise ProviderSettingsError("auth.notAuthenticated")
        if not (await group_access(db, user.id)).personalProviders:
            raise ProviderSettingsError("provider.personalDisabled")
        settings = await SettingsStore.load(
            db, UserAiSettings, user_id=user.id, for_update=for_update
        )
        for item in settings.providers:
            item.owner_id = user.id
        return settings, user.id

    @staticmethod
    async def save(
        db: AsyncSession, settings: AiSettingsDocument, owner_id: UUID | None
    ) -> None:
        await SettingsStore.save(db, settings, user_id=owner_id)

    @classmethod
    async def save_virtual_provider(
        cls,
        db: AsyncSession,
        settings: AiSettingsDocument,
        owner_id: UUID | None,
        *,
        adapter_type: str,
        name: str,
        enabled: bool | None,
        trust_level: TrustLevel,
        pseudonymization_enabled: bool,
        memory_policy: MemoryPolicy,
        provider_config: LlmProviderConfig | None = None,
    ) -> LlmProviderConfig:
        if adapter_type not in {"adaptive", INTERNAL_ADAPTER_TYPE}:
            raise ProviderSettingsError("provider.configurationInvalid")
        if provider_config is None:
            provider_config = LlmProviderConfig(name=name, adapter_type=adapter_type, owner_id=owner_id)
            settings.providers.append(provider_config)
        else:
            if provider_config.adapter_type != adapter_type:
                raise ProviderSettingsError("provider.configurationInvalid")
            provider_config.name = name
        provider_config.trust_level = trust_level
        provider_config.pseudonymization_enabled = pseudonymization_enabled
        provider_config.memory_policy = memory_policy
        if enabled is not None and enabled != provider_config.enabled:
            provider_config.enabled = enabled
            if not enabled:
                await clear_invalid_model_defaults(
                    db, settings, owner_id,
                    {item.id for item in settings.models if item.provider_id == provider_config.id},
                )
        await cls.save(db, settings, owner_id)
        return provider_config

    @classmethod
    async def save_internal_realtime_model(
        cls, db: AsyncSession, settings: AiSettingsDocument, owner_id: UUID | None,
        *, provider_config: LlmProviderConfig, name: str, config: InternalVoiceConfig,
        current: ModelConfig | None = None, enabled: bool | None = None,
    ) -> None:
        model_id = current.id if current else uuid4()
        value = ModelConfig(
            id=model_id,
            provider_id=provider_config.id,
            model_id=current.model_id if current else f"{INTERNAL_ADAPTER_TYPE}-{model_id.hex}",
            name=name,
            origin=ModelOrigin.MANUAL,
            enabled=enabled if enabled is not None else (current.enabled if current else True),
            capabilities={ModelCapability.REALTIME_AUDIO},
            input_modalities={ModelInputModality.AUDIO},
            realtime_voice=config.voice,
            supports_tools=False,
            config=config.model_dump(mode="json", exclude_none=True),
        )
        inventory = await _reference_inventory(db, settings, owner_id)
        if resolve_internal_stack(inventory, provider_config, value) is None:
            raise ProviderSettingsError("provider.configurationInvalid", field="config")
        if current is None:
            settings.models.append(value)
        else:
            settings.models[settings.models.index(current)] = value
            if current.enabled and not value.enabled:
                await clear_invalid_model_defaults(db, settings, owner_id, {value.id})
        await cls.save(db, settings, owner_id)
        await db.commit()

    @classmethod
    async def save_configured_provider(
        cls,
        db: AsyncSession,
        settings: AiSettingsDocument,
        *,
        adapter_type: str,
        credential_kind: str,
        name: str,
        config: dict[str, Any],
        api_key: str | None,
        remove_api_key: bool,
        trust_level: TrustLevel,
        pseudonymization_enabled: bool,
        memory_policy: MemoryPolicy,
        provider_config: LlmProviderConfig | None = None,
        websocket_enabled: bool | None = None,
        owner_id: UUID | None = None,
        load_credential: CredentialLoader,
        store_credential: CredentialStore,
        delete_credential: CredentialDelete,
    ) -> LlmProviderConfig:
        credential_id = provider_config.credential_id if provider_config else None
        stripped_key = api_key.strip() if api_key else ""
        connection_changed = False
        if provider_config is not None:
            previous_connection = dict(provider_config.config)
            next_connection = dict(config)
            previous_connection.pop("send_image_response_format", None)
            next_connection.pop("send_image_response_format", None)
            if same_account_endpoint(provider_config, next_connection.get("base_url")):
                # The same account and catalog back all three MiniMax protocols.
                for key in ("api_type", "base_url"):
                    previous_connection.pop(key, None)
                    next_connection.pop(key, None)
            connection_changed = previous_connection != next_connection or bool(stripped_key) or remove_api_key
        invalidated_model_ids = (
            {item.id for item in settings.models if item.provider_id == provider_config.id}
            if provider_config is not None and connection_changed
            else set()
        )
        private_candidates = private_models(settings, invalidated_model_ids) if invalidated_model_ids else set()
        if remove_api_key and credential_id:
            await delete_credential(
                db, credential_id, owner_id=provider_config.owner_id
            )
            credential_id = None
        elif stripped_key:
            existing = (
                await load_credential(
                    db, credential_id, owner_id=provider_config.owner_id
                )
                if credential_id
                else None
            )
            if existing is not None and adapter_type in PROVIDER_ADAPTERS and adapter_type != "azure-speech":
                # A replacement key may change accounts. Native replay is bound to the credential ID.
                await delete_credential(db, existing.id, owner_id=provider_config.owner_id)
                existing = None
            credential = await store_credential(
                db,
                owner_id=provider_config.owner_id if provider_config else owner_id,
                kind=credential_kind,
                label=name,
                payload={"api_key": stripped_key},
                credential=existing,
            )
            credential_id = credential.id
        if provider_config is None:
            provider_config = LlmProviderConfig(name=name, adapter_type=adapter_type)
            provider_config.owner_id = owner_id
            settings.providers.append(provider_config)
        provider_config.name = name
        provider_config.trust_level = trust_level
        provider_config.pseudonymization_enabled = pseudonymization_enabled
        provider_config.memory_policy = memory_policy
        if websocket_enabled is not None:
            provider_config.websocket_enabled = websocket_enabled
        provider_config.credential_id = credential_id
        provider_config.config = config
        if connection_changed:
            provider_config.models_last_synced_at = None
            for item in settings.models:
                if item.provider_id == provider_config.id:
                    item.discovered_max_prompt_tokens = None
                    item.discovered_max_output_tokens = None
                    if item.origin == ModelOrigin.DISCOVERED:
                        item.availability = ModelAvailability.MISSING
            await clear_invalid_model_defaults(
                db,
                settings,
                owner_id,
                invalidated_model_ids,
                private_candidates=private_candidates,
            )
        await cls.save(db, settings, owner_id)
        return provider_config

    @classmethod
    async def set_provider_enabled(
        cls,
        db: AsyncSession,
        settings: AiSettingsDocument,
        owner_id: UUID | None,
        provider_id: UUID,
        enabled: bool,
    ) -> None:
        value = provider(settings, provider_id)
        value.enabled = enabled
        await clear_invalid_model_defaults(
            db,
            settings,
            owner_id,
            {item.id for item in settings.models if item.provider_id == provider_id},
        )
        await cls.save(db, settings, owner_id)
        await db.commit()

    @classmethod
    async def set_provider_memory_policy(
        cls,
        db: AsyncSession,
        settings: AiSettingsDocument,
        owner_id: UUID | None,
        provider_id: UUID,
        memory_policy: MemoryPolicy,
    ) -> None:
        value = provider(settings, provider_id)
        value.memory_policy = memory_policy
        await cls.save(db, settings, owner_id)
        await db.commit()

    @classmethod
    async def set_provider_policy(
        cls,
        db: AsyncSession,
        settings: AiSettingsDocument,
        owner_id: UUID | None,
        provider_id: UUID,
        *,
        trust_level: TrustLevel,
        pseudonymization_enabled: bool,
        memory_policy: MemoryPolicy,
        name: str | None = None,
        websocket_enabled: bool | None = None,
    ) -> None:
        value = provider(settings, provider_id)
        if name is not None:
            value.name = name
        value.trust_level = trust_level
        value.pseudonymization_enabled = pseudonymization_enabled
        value.memory_policy = memory_policy
        if websocket_enabled is not None and value.adapter_type == "openai-codex":
            value.websocket_enabled = websocket_enabled
        await cls.save(db, settings, owner_id)
        await db.commit()

    @staticmethod
    async def provider_sync_fingerprint(
        db: AsyncSession,
        value: LlmProviderConfig,
        *,
        load_credential: CredentialLoader,
    ) -> tuple[str, UUID | None, dict[str, Any], bytes | str | None]:
        credential = (
            await load_credential(
                db,
                value.credential_id,
                owner_id=value.owner_id,
                populate_existing=True,
            )
            if value.credential_id
            else None
        )
        credential_fingerprint = credential.encrypted_payload if credential else None
        if credential and value.adapter_type == "openai-codex":
            credential_fingerprint = str(credential.metadata_json.get("accountId") or "")
        return (
            value.adapter_type,
            value.credential_id,
            dict(value.config),
            credential_fingerprint,
        )

    @classmethod
    async def synchronize_models(
        cls,
        db: AsyncSession,
        provider_id: UUID,
        *,
        load_settings: ScopedSettingsLoader,
        discover_models: ModelDiscovery,
        load_credential: CredentialLoader,
    ) -> tuple[AiSettingsDocument, UUID | None]:
        settings, owner_id = await load_settings(False)
        snapshot_provider = provider(settings, provider_id).model_copy(deep=True)
        if snapshot_provider.adapter_type in {"adaptive", INTERNAL_ADAPTER_TYPE}:
            raise ProviderSettingsError("provider.discoveryUnsupported")
        snapshot = await cls.provider_sync_fingerprint(
            db, snapshot_provider, load_credential=load_credential
        )
        try:
            discovered = await discover_models(db, provider=snapshot_provider)
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderDiscoveryError from exc

        settings, current_owner_id = await load_settings(True)
        if current_owner_id != owner_id:
            raise ProviderSettingsError("provider.configurationChanged")
        current_provider = provider(settings, provider_id)
        if snapshot != await cls.provider_sync_fingerprint(
            db, current_provider, load_credential=load_credential
        ):
            raise ProviderSettingsError("provider.configurationChanged")
        previous_ids = {item.id for item in settings.models if item.provider_id == provider_id}
        private_candidates = private_models(settings, previous_ids)
        cls._reconcile_discovered_models(settings, current_provider, discovered)
        await clear_invalid_model_defaults(
            db,
            settings,
            owner_id,
            previous_ids,
            private_candidates=private_candidates,
        )
        await cls.save(db, settings, owner_id)
        await db.commit()
        return settings, owner_id

    @staticmethod
    def _reconcile_discovered_models(
        settings: AiSettingsDocument,
        provider_config: LlmProviderConfig,
        discovered: list[DiscoveredModel],
    ) -> None:
        synced_at = datetime.now(UTC)
        openai = is_openai_voice_provider(provider_config)
        # Unsupported ID-only entries must not reappear as ordinary chat models.
        discovered_by_id = {item.id: item for item in discovered if not (openai and unsupported_voice_id(item.id))}
        if is_minimax(provider_config):
            # /models only lists language models. These entries are not proof of plan access.
            for model_id, capabilities in MEDIA_MODELS.items():
                discovered_by_id[model_id] = DiscoveredModel(
                    id=model_id, capabilities=set(capabilities),
                    capabilities_authoritative=True, supports_tools=False, supports_parallel_tool_calls=False,
                )
        existing_by_id = {
            item.model_id: item
            for item in settings.models
            if item.provider_id == provider_config.id
        }
        for external_id, discovered_model in discovered_by_id.items():
            family = openai and openai_realtime_id(external_id)
            realtime = openai and (
                discovered_model.capabilities == {ModelCapability.REALTIME_AUDIO}
                or family and "capabilities" not in discovered_model.model_fields_set
            )
            if realtime:
                # Respect explicit catalog restrictions; never enable a new audio destination on sync.
                discovered_model = discovered_model.model_copy(update={
                    "capabilities": {ModelCapability.REALTIME_AUDIO},
                    "supports_tools": discovered_model.metadata.get("supports_tools", family) is True,
                    "supports_parallel_tool_calls": False,
                    "native_for_chat_provider": False,
                })
            discovery_metadata = discovered_model.metadata
            adapter_type = provider_config.adapter_type
            discovered_context = _discovered_context_window(discovery_metadata, adapter_type)
            prompt_cap = None
            output_cap = discovered_model.discovered_max_output_tokens
            if provider_config.adapter_type == "github-copilot":
                prompt_cap = discovery_metadata.get("copilot_max_prompt_tokens")
                output_cap = discovery_metadata.get("copilot_max_output_tokens")
            elif provider_config.adapter_type == "anthropic" or provider_config.config.get("api_type") == "messages":
                prompt_cap = discovery_metadata.get("context_length")
                output_cap = discovery_metadata.get("anthropic_max_output_tokens")
            if (
                provider_config.adapter_type == "openai-compatible"
                and "capabilities" in discovered_model.model_fields_set
            ):
                discovery_metadata["discovered_capabilities"] = sorted(discovered_model.capabilities)
            value = existing_by_id.get(external_id)
            if value is not None:
                value.discovered_max_prompt_tokens = prompt_cap
                value.discovered_max_output_tokens = output_cap
                if provider_config.adapter_type == "openai-codex" and value.origin == ModelOrigin.MANUAL:
                    value.discovery_metadata.update({
                        key: discovered_model.metadata[key]
                        for key in ("api_model_id", "service_tier", "supports_reasoning_effort_updates")
                        if key in discovered_model.metadata
                    })
                    for key in ("max_model_len", "max_context_window"):
                        value.discovery_metadata.pop(key, None)
                        if key in discovery_metadata:
                            value.discovery_metadata[key] = discovery_metadata[key]
                if value.origin == ModelOrigin.MANUAL:
                    if adapter_type in {"openai-compatible", "lemonade"}:
                        for key in ("reasoning_efforts", "default_reasoning_effort", "supports_reasoning"):
                            if key in discovery_metadata:
                                value.discovery_metadata[key] = discovery_metadata[key]
                            else:
                                value.discovery_metadata.pop(key, None)
                    value.discovered_context_window_tokens = discovered_context
                    value.resolve_context_window(adapter_type)
            if value is None:
                name = discovered_model.metadata.get("name")
                context_window = discovered_context or 128_000
                supports_tools = discovered_model.metadata.get("supports_tools")
                supports_parallel = discovered_model.metadata.get(
                    "supports_parallel_tool_calls"
                )
                input_modalities = discovered_model.metadata.get("input_modalities")
                supports_image = discovered_model.metadata.get("supports_image_input")
                is_lemonade = provider_config.adapter_type == "lemonade"
                value = ModelConfig(
                        provider_id=provider_config.id,
                        model_id=external_id,
                        name=name if isinstance(name, str) else None,
                        enabled=(
                            discovered_model.metadata.get("native_for_chat_provider")
                            is True
                        ),
                        origin=ModelOrigin.DISCOVERED,
                        last_seen_at=synced_at,
                        discovery_metadata=discovery_metadata,
                        capabilities=discovered_model.capabilities,
                        context_window_tokens=context_window,
                        discovered_context_window_tokens=discovered_context,
                        context_window_mode="recommended",
                        discovered_max_prompt_tokens=prompt_cap,
                        discovered_max_output_tokens=output_cap,
                        supports_parallel_tool_calls=(
                            supports_parallel
                            if isinstance(supports_parallel, bool)
                            else not is_lemonade
                        ),
                        supports_tools=(
                            supports_tools
                            if isinstance(supports_tools, bool)
                            else not is_lemonade
                        ),
                        supports_streaming=(
                            ModelCapability.CHAT in discovered_model.capabilities
                        ),
                        input_modalities=(
                            input_modalities
                            if isinstance(input_modalities, list)
                            else (
                                [ModelInputModality.TEXT, ModelInputModality.IMAGE]
                                if supports_image is True
                                else [ModelInputModality.TEXT]
                            )
                        ),
                )
                value.resolve_context_window(provider_config.adapter_type)
                settings.models.append(value)
            elif value.origin == ModelOrigin.DISCOVERED:
                value.availability = ModelAvailability.AVAILABLE
                value.last_seen_at = synced_at
                previous_capabilities = value.discovery_metadata.get("discovered_capabilities")
                if realtime and previous_capabilities is None:
                    # Previously, ID-only entries inherited the generic chat fallback.
                    previous_capabilities = [ModelCapability.CHAT]
                current_capabilities = discovery_metadata.get("discovered_capabilities")
                if (
                    provider_config.adapter_type == "openai-compatible"
                    and current_capabilities is None
                    and isinstance(previous_capabilities, list)
                ):
                    discovery_metadata["discovered_capabilities"] = previous_capabilities
                capabilities_overridden = (
                    value.discovery_metadata.get("capabilities_overridden") is True
                    or not isinstance(previous_capabilities, list)
                    or set(previous_capabilities) != value.capabilities
                )
                if (
                    provider_config.adapter_type == "openai-compatible"
                    and capabilities_overridden
                    and (
                        current_capabilities is not None
                        or isinstance(previous_capabilities, list)
                        or value.discovery_metadata.get("capabilities_overridden") is True
                    )
                ):
                    discovery_metadata["capabilities_overridden"] = True
                if (
                    provider_config.adapter_type == "openai-compatible"
                    and not capabilities_overridden
                    and current_capabilities is not None
                ):
                    if ModelCapability.CHAT not in value.capabilities and ModelCapability.CHAT in discovered_model.capabilities:
                        value.supports_streaming = True
                    value.capabilities = discovered_model.capabilities
                    if realtime:
                        value.supports_streaming = value.supports_parallel_tool_calls = False
                        if value.supports_tools or value.discovery_metadata.get("supports_tools") is False:
                            value.supports_tools = discovery_metadata.get("supports_tools") is True
                value.discovery_metadata = discovery_metadata
                value.discovered_context_window_tokens = discovered_context
                value.resolve_context_window(adapter_type)
                input_modalities = discovered_model.metadata.get("input_modalities")
                supports_image = discovered_model.metadata.get("supports_image_input")
                if isinstance(input_modalities, list):
                    value.input_modalities = {
                        ModelInputModality(item) for item in input_modalities
                    }
                elif isinstance(supports_image, bool):
                    value.input_modalities = {ModelInputModality.TEXT}
                    if supports_image:
                        value.input_modalities.add(ModelInputModality.IMAGE)
                if (
                    provider_config.adapter_type == "lemonade"
                    or (not realtime and discovered_model.metadata.get("capabilities_authoritative") is True)
                ):
                    value.capabilities = discovered_model.capabilities
                    supports_parallel = discovered_model.metadata.get(
                        "supports_parallel_tool_calls"
                    )
                    supports_tools = discovered_model.metadata.get("supports_tools")
                    value.supports_tools = (
                        supports_tools if isinstance(supports_tools, bool) else False
                    )
                    value.supports_parallel_tool_calls = (
                        supports_parallel
                        if value.supports_tools
                        and isinstance(supports_parallel, bool)
                        else False
                    )
                    value.supports_streaming = (
                        ModelCapability.CHAT in discovered_model.capabilities
                    )
                if value.capabilities == {ModelCapability.DECISION}:
                    value.validate_runtime_limits()
        settings.models = [
            item for item in settings.models
            if not (item.provider_id == provider_config.id
                    and item.origin == ModelOrigin.DISCOVERED and item.model_id not in discovered_by_id)
        ]
        for value in settings.models:
            if (
                value.provider_id == provider_config.id
                and value.model_id not in discovered_by_id
            ):
                value.discovered_max_prompt_tokens = None
                value.discovered_max_output_tokens = None
                if provider_config.adapter_type in {"openai-compatible", "lemonade"}:
                    for key in ("reasoning_efforts", "default_reasoning_effort", "supports_reasoning"):
                        value.discovery_metadata.pop(key, None)
        provider_config.models_last_synced_at = synced_at

    @classmethod
    async def create_manual_model(
        cls,
        db: AsyncSession,
        settings: AiSettingsDocument,
        owner_id: UUID | None,
        provider_id: UUID,
        values: dict[str, Any],
        enabled: bool | None,
    ) -> None:
        owner = provider(settings, provider_id)
        await _validate_adaptive(db, settings, owner, values=values)
        if owner.adapter_type == "github-copilot":
            raise ProviderSettingsError("provider.modelCapabilityUnavailable")
        if owner.adapter_type == INTERNAL_ADAPTER_TYPE:
            raise ProviderSettingsError("provider.configurationInvalid", field="config")
        _ensure_unique_model_id(
            settings, provider_id=provider_id, model_id=values["model_id"]
        )
        value = ModelConfig(
                provider_id=provider_id,
                origin=ModelOrigin.MANUAL,
                enabled=enabled if enabled is not None else True,
                **values,
        )
        if value.capabilities == {ModelCapability.CHAT} and is_openai_voice_provider(owner) and openai_realtime_id(value.model_id):
            value.capabilities = {ModelCapability.REALTIME_AUDIO}
        _validate_realtime_model(owner, value)
        value.resolve_context_window(owner.adapter_type)
        settings.models.append(value)
        await cls.save(db, settings, owner_id)
        await db.commit()

    @classmethod
    async def update_model(
        cls,
        db: AsyncSession,
        settings: AiSettingsDocument,
        owner_id: UUID | None,
        model_id: UUID,
        values: dict[str, Any],
        enabled: bool | None,
    ) -> None:
        current = model(settings, model_id)
        await _validate_adaptive(db, settings, provider(settings, current.provider_id), values=values)
        if (
            current.origin == ModelOrigin.DISCOVERED
            and values["model_id"] != current.model_id
        ):
            raise ProviderSettingsError(
                "provider.discoveredModelIdImmutable", field="modelId"
            )
        candidate = current.model_dump()
        candidate.update(values)
        if (candidate["provider_id"], candidate["model_id"]) != (current.provider_id, current.model_id):
            candidate["discovered_context_window_tokens"] = None
        if "use_discovered_context_window" in values and "context_window_mode" not in values:
            candidate.pop("context_window_mode", None)
        if enabled is not None:
            if enabled and current.availability == ModelAvailability.MISSING:
                raise ProviderSettingsError("provider.modelUnavailable")
            candidate["enabled"] = enabled
        try:
            validated = ModelConfig.model_validate(candidate)
        except ValidationError as exc:
            raise ProviderSettingsError("provider.configurationInvalid") from exc
        model_provider = provider(settings, validated.provider_id)
        if model_provider.adapter_type == INTERNAL_ADAPTER_TYPE:
            raise ProviderSettingsError("provider.modelCapabilityUnavailable")
        if (
            model_provider.adapter_type == "lemonade" and current.origin == ModelOrigin.DISCOVERED
            and validated.capabilities != current.capabilities
            and ModelCapability.DECISION in current.capabilities | validated.capabilities
        ):
            raise ProviderSettingsError("provider.modelCapabilityUnavailable", field="capabilities")
        _validate_realtime_model(model_provider, validated)
        if (
            model_provider.adapter_type == "openai-compatible"
            and current.origin == ModelOrigin.DISCOVERED
            and validated.capabilities != current.capabilities
        ):
            validated.discovery_metadata["capabilities_overridden"] = True
        _ensure_unique_model_id(
            settings,
            provider_id=validated.provider_id,
            model_id=validated.model_id,
            exclude_id=current.id,
        )
        if (validated.provider_id, validated.model_id) != (current.provider_id, current.model_id):
            validated.discovered_max_prompt_tokens = None
            validated.discovered_max_output_tokens = None
            validated.discovery_metadata = {
                key: value for key, value in validated.discovery_metadata.items()
                if key not in {"api_model_id", "service_tier", "supports_reasoning_effort_updates",
                               "max_model_len", "max_context_window", "reasoning_efforts",
                               "default_reasoning_effort", "supports_reasoning"}
            }
        validated.resolve_context_window(model_provider.adapter_type)
        private_candidates = private_models(settings, {current.id})
        settings.models[settings.models.index(current)] = validated
        await clear_invalid_model_defaults(
            db, settings, owner_id, {validated.id}, private_candidates=private_candidates,
        )
        await cls.save(db, settings, owner_id)
        await db.commit()

    @classmethod
    async def set_model_enabled(
        cls,
        db: AsyncSession,
        settings: AiSettingsDocument,
        owner_id: UUID | None,
        model_id: UUID,
        enabled: bool,
    ) -> None:
        value = model(settings, model_id)
        if enabled and value.availability == ModelAvailability.MISSING:
            raise ProviderSettingsError("provider.modelUnavailable")
        if enabled:
            owner = provider(settings, value.provider_id)
            if owner.adapter_type == INTERNAL_ADAPTER_TYPE:
                inventory = await _reference_inventory(db, settings, owner_id)
                if resolve_internal_stack(inventory, owner, value) is None:
                    raise ProviderSettingsError("provider.configurationInvalid", field="config")
            elif owner.adapter_type == "adaptive":
                await _validate_adaptive(db, settings, owner, values={"config": value.config})
        value.enabled = enabled
        await clear_invalid_model_defaults(
            db, settings, owner_id, {value.id}, private_candidates=private_models(settings, {value.id}),
        )
        await cls.save(db, settings, owner_id)
        await db.commit()

    @classmethod
    async def delete_model(
        cls,
        db: AsyncSession,
        settings: AiSettingsDocument,
        owner_id: UUID | None,
        model_id: UUID,
    ) -> None:
        value = model(settings, model_id)
        private_candidates = private_models(settings, {value.id})
        settings.models.remove(value)
        await clear_invalid_model_defaults(
            db, settings, owner_id, {value.id}, private_candidates=private_candidates,
        )
        await cls.save(db, settings, owner_id)
        await db.commit()

    @classmethod
    async def delete_provider(
        cls,
        db: AsyncSession,
        settings: AiSettingsDocument,
        owner_id: UUID | None,
        provider_id: UUID,
        *,
        delete_credential: CredentialDelete,
    ) -> None:
        value = provider(settings, provider_id)
        removed_model_ids = {
            item.id for item in settings.models if item.provider_id == provider_id
        }
        private_candidates = private_models(settings, removed_model_ids)
        settings.providers = [
            item for item in settings.providers if item.id != provider_id
        ]
        settings.models = [
            item for item in settings.models if item.provider_id != provider_id
        ]
        await clear_invalid_model_defaults(
            db, settings, owner_id, removed_model_ids, private_candidates=private_candidates,
        )
        if value.credential_id:
            await delete_credential(
                db, value.credential_id, owner_id=value.owner_id
            )
        await cls.save(db, settings, owner_id)
        await db.commit()

    @classmethod
    async def connect_codex(
        cls,
        db: AsyncSession,
        settings: AiSettingsDocument,
        token: dict[str, Any],
        owner_id: UUID | None,
        *,
        provider_id: UUID | None,
        new_provider: LlmProviderConfig | None,
        store_credential: CredentialStore,
    ) -> LlmProviderConfig:
        value = cls.codex_provider(settings, provider_id) if provider_id else new_provider
        if value is None or value.owner_id != owner_id:
            raise ProviderSettingsError("provider.notFound")
        existing = None
        if value.credential_id is not None:
            existing = await db.scalar(scoped_credentials(owner_id).where(
                Credential.id == value.credential_id, Credential.kind == "codex-oauth",
            ))
        previous_account = str(existing.metadata_json.get("accountId") or "") if existing else ""
        account_changed = previous_account != str(token.get("account_id") or "")
        credential = await store_credential(
            db,
            owner_id=owner_id,
            kind="codex-oauth",
            label=value.name,
            payload=token,
            metadata={"accountId": token.get("account_id"), "quotaRevision": uuid4().hex},
            # Provider-issued continuation items are scoped to this credential ID.
            credential=None if account_changed else existing,
        )
        if provider_id is None:
            settings.providers.append(value)
        if value.credential_id != credential.id:
            for item in settings.models:
                if item.provider_id == value.id:
                    item.discovered_max_output_tokens = None
        value.credential_id = credential.id
        if existing is not None and account_changed:
            await db.delete(existing)
        await cls.save(db, settings, owner_id)
        await db.commit()
        return value

    @staticmethod
    def codex_provider(settings: AiSettingsDocument, provider_id: UUID) -> LlmProviderConfig:
        value = provider(settings, provider_id)
        if value.adapter_type != "openai-codex":
            raise ProviderSettingsError("provider.notFound")
        return value

    @classmethod
    async def disconnect_codex(
        cls,
        db: AsyncSession,
        settings: AiSettingsDocument,
        owner_id: UUID | None,
        provider_id: UUID,
    ) -> None:
        value = cls.codex_provider(settings, provider_id)
        if value.credential_id is None:
            return
        credential = await db.scalar(scoped_credentials(owner_id).where(
            Credential.id == value.credential_id, Credential.kind == "codex-oauth",
        ))
        value.credential_id = None
        if credential is not None:
            await db.delete(credential)
        affected_model_ids = set()
        for item in settings.models:
            if item.provider_id == provider_id:
                item.discovered_max_output_tokens = None
                affected_model_ids.add(item.id)
        await clear_invalid_model_defaults(
            db, settings, owner_id, affected_model_ids
        )
        await cls.save(db, settings, owner_id)
        await db.commit()
