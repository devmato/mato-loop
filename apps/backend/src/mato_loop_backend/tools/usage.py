from mato_loop_backend.models import UserAccount
from mato_loop_backend.permissions.policy import PermissionRequest
from mato_loop_backend.providers.adapters import quota_fetcher
from mato_loop_backend.providers.quota import display_quota, read_quota, visible_quota_connection
from mato_loop_backend.providers.usage import session_token_usage
from mato_loop_backend.settings import load_effective_ai
from mato_loop_backend.tools.access import allow
from mato_loop_backend.tools.actions import _SESSION_READ
from mato_loop_backend.tools.arguments import ToolArguments
from mato_loop_backend.tools.context import ToolContext
from mato_loop_backend.tools.contracts import ToolDefinition, ToolResult


def usage_permission(context: ToolContext) -> PermissionRequest:
    return PermissionRequest(
        capability=_SESSION_READ.capability, resource_type="session_usage", resource_scope=str(context.session.id),
        action_kind="get_usage", risk_level="low", title="Verbrauch anzeigen?",
        summary="Der Agent möchte Kontext, Tokenverbrauch mit Subagenten und verfügbares Provider-Kontingent lesen.",
    )


async def _get_usage(_arguments: ToolArguments, context: ToolContext) -> ToolResult:
    from mato_loop_backend.sessions.service import provider_for_session, session_model_context

    if not await allow(context, usage_permission(context)):
        return ToolResult.error("permission.denied")
    db, session = context.db, context.session
    result = await session_token_usage(db, session.id, session.user_id)
    ai = await load_effective_ai(db, session.user_id)
    model = next((item for item in ai.models if item.id == context.model_id), None)
    if model is not None and (sample := await session_model_context(db, session.id, model)):
        used, limit = sample["estimatedInputTokens"], sample["inputBudgetTokens"]
        result["context"] = {
            "estimatedInputTokens": used, "inputBudgetTokens": limit, "estimatedRemainingTokens": max(0, limit - used),
        }

    provider = provider_for_session(ai, model)
    if provider is not None and quota_fetcher(provider) is not None:
        user = await db.get(UserAccount, session.user_id, populate_existing=True)
        if user is not None and user.is_active and (connection := await visible_quota_connection(db, provider, user)):
            quota = display_quota(await read_quota(db, connection))
            if quota and quota.windows:
                result["quota"] = quota.model_dump(mode="json", by_alias=True, exclude_none=True, exclude={"fresh_until"})
    return ToolResult.json(result)


GET_USAGE = ToolDefinition(
    "get_usage",
    "Read this session's context budget, total token usage including subagents, and last known provider quota. "
    "Use only on user request or when instructed by the active agent profile.",
    ToolArguments, _get_usage, group="sessions", label="Tokenverbrauch und Kontingent", icon="data_usage",
    actions=(_SESSION_READ,),
)
