import hashlib
import json

from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.models import ChatSession
from mato_loop_backend.settings import (
    GeneralSettings,
    SettingsStore,
    TrustLevel,
    effective_model_trust,
)


async def effective_session_trust(db: AsyncSession, session: ChatSession) -> TrustLevel:
    general = await SettingsStore.load(db, GeneralSettings)
    if not general.model_trust_enabled:
        return TrustLevel.PRIVATE
    return TrustLevel(session.trust_level or TrustLevel.PRIVATE.value)


def session_visibility_filters(readable_by: TrustLevel) -> list:
    return [ChatSession.trust_level == TrustLevel.PUBLIC.value] if readable_by == TrustLevel.PUBLIC else []


def handoff_model_binding(model, provider) -> list[str] | None:
    if model is None or provider is None:
        return None
    binding = [str(model.id), str(provider.id), model.model_id]
    if provider.adapter_type == "adaptive":
        routing = json.dumps([provider.config, model.config], sort_keys=True, default=str)
        binding.append(hashlib.sha256(routing.encode()).hexdigest())
    return [*binding, effective_model_trust(provider, model).value]
