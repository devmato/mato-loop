from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel

from mato_loop_backend.providers.reasoning import ReasoningProfile, reasoning_profile
from mato_loop_backend.settings.models import (
    AiSettingsBase,
    LlmProviderConfig,
    ModelAvailability,
    ModelCapability,
    ModelConfig,
    ReasoningEffort,
    TrustLevel,
    effective_model_trust,
)


class AdaptiveTarget(BaseModel, extra="forbid"):
    model_id: UUID
    reasoning_effort: ReasoningEffort | None = None


class AdaptiveProviderConfig(BaseModel, extra="forbid"):
    classifier: AdaptiveTarget


class AdaptiveRoutes(BaseModel, extra="forbid"):
    fast: AdaptiveTarget
    thorough: AdaptiveTarget
    expert: AdaptiveTarget


def model_reasoning_profile(
    provider: LlmProviderConfig, model: ModelConfig
) -> ReasoningProfile | None:
    if provider.adapter_type == "adaptive" or ModelCapability.DECISION in model.capabilities:
        return None
    api_type = (
        "chat_completions"
        if provider.adapter_type == "lemonade"
        else provider.config.get("api_type", "chat_completions")
    )
    if provider.adapter_type == "github-copilot":
        api_type = model.discovery_metadata.get("copilot_api_type")
    profile = reasoning_profile(model.model_id, model.discovery_metadata)
    return (
        profile
        if provider.adapter_type == "openai-codex" or api_type == "chat_completions"
        or profile and profile.supports_responses
        else None
    )


def model_enabled(provider: LlmProviderConfig, model: ModelConfig) -> bool:
    return (
        provider.enabled and model.enabled and model.availability == ModelAvailability.AVAILABLE
        and (provider.credential_id is not None or provider.adapter_type not in {
            "openai-codex", "github-copilot", "anthropic",
        })
    )


def adaptive_target(provider: LlmProviderConfig, model: ModelConfig) -> bool:
    return (
        provider.adapter_type in {
            "openai-compatible", "openai-codex", "github-copilot", "anthropic", "lemonade",
        }
        and model_enabled(provider, model)
        and (ModelCapability.CHAT in model.capabilities or (
            provider.adapter_type in {"lemonade", "openai-compatible"}
            and model.capabilities == {ModelCapability.DECISION}
        ))
        and "classifier" not in provider.config
        and AdaptiveRoutes.model_fields.keys().isdisjoint(model.config)
        and (
            provider.adapter_type != "github-copilot"
            or model.discovery_metadata.get("copilot_api_type") in ("chat_completions", "responses")
        )
    )


def direct_chat_target(provider: LlmProviderConfig, model: ModelConfig) -> bool:
    return ModelCapability.CHAT in model.capabilities and adaptive_target(provider, model)


def resolve_bindings(
    ai: AiSettingsBase, provider: LlmProviderConfig, routes: AdaptiveRoutes | None = None,
) -> dict[str, tuple[ModelConfig, ReasoningEffort | None]]:
    """Validate settings before saving, including for disabled virtual models."""
    if provider.adapter_type != "adaptive" or provider.credential_id is not None:
        raise ValueError("Invalid adaptive provider")
    bindings = {"classifier": AdaptiveProviderConfig.model_validate(provider.config).classifier}
    if routes is not None:
        bindings.update(dict(routes))
    providers = {item.id: item for item in ai.providers}
    models = {item.id: item for item in ai.models}
    resolved = {}
    for role, binding in bindings.items():
        model = models.get(binding.model_id)
        owner = providers.get(model.provider_id) if model else None
        eligible = adaptive_target if role == "classifier" else direct_chat_target
        if (
            model is None or owner is None or owner.owner_id not in (None, provider.owner_id)
            or not eligible(owner, model)
            or (role != "classifier" and not model.supports_tools)
        ):
            raise ValueError("Unavailable adaptive target")
        effort = binding.reasoning_effort
        if effort is not None:
            profile = model_reasoning_profile(owner, model)
            if profile is None or effort not in profile.options:
                raise ValueError("Unsupported adaptive reasoning effort")
        resolved[role] = (model, effort)
    return resolved


def resolve_targets(
    ai: AiSettingsBase, provider: LlmProviderConfig, model: ModelConfig,
) -> dict[str, tuple[ModelConfig, ReasoningEffort | None]]:
    """Resolve all four direct destinations against the current effective inventory."""
    if (
        model.provider_id != provider.id or not model_enabled(provider, model)
        or model.capabilities != {ModelCapability.CHAT} or not model.supports_tools
        or provider not in ai.providers or model not in ai.models
    ):
        raise ValueError("Unavailable adaptive model")
    return resolve_bindings(ai, provider, AdaptiveRoutes.model_validate(model.config))


def adaptive_trust(ai: AiSettingsBase, provider: LlmProviderConfig, model: ModelConfig) -> TrustLevel:
    """Use the least private possible destination before classification, never for tool grants."""
    try:
        targets = resolve_targets(ai, provider, model)
    except ValueError:
        return TrustLevel.PUBLIC
    owners = {item.id: item for item in ai.providers}
    return TrustLevel.PRIVATE if all(
        effective_model_trust(owners[target.provider_id], target) == TrustLevel.PRIVATE
        for target, _ in targets.values()
    ) else TrustLevel.PUBLIC
