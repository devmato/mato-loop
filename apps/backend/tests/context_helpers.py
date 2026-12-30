"""Context projection setup shared by context and file-output tests."""

from mato_loop_backend.agent.context import ContextManager
from mato_loop_backend.providers.service import ProviderService
from mato_loop_backend.settings.models import LlmProviderConfig, TrustLevel


def _request_estimator(model, *, tools=None, target_trust_level=TrustLevel.PUBLIC, **options):
    provider = LlmProviderConfig(
        id=model.provider_id, name="Test", adapter_type="openai-compatible",
        pseudonymization_enabled=False,
    )

    async def estimate(messages):
        prepared = await ProviderService.prepare_request(
            provider=provider, model=model, messages=messages, tools=tools or [],
            target_trust_level=target_trust_level, **options,
        )
        estimate.prepared = prepared
        return prepared.estimated_input_tokens

    return estimate


async def _build_context(db, *, chat_session, records, canonical_records=None, tool_schemas,
                         estimator_trust_level=TrustLevel.PUBLIC, **kwargs):
    history = await ContextManager.history(db, chat_session.id, records, canonical_records)
    estimate = _request_estimator(kwargs["model"], tools=tool_schemas, target_trust_level=estimator_trust_level,
                                  chat=True, live_refs=kwargs.get("available_secret_references"))
    return await ContextManager.build(
        db, chat_session=chat_session, history=history, **kwargs,
        estimate_request=estimate, current_request=lambda: estimate.prepared,
    )
