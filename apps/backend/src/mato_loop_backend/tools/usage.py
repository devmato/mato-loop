from typing import Literal

from pydantic import Field, model_validator

from mato_loop_backend.models import UserAccount
from mato_loop_backend.permissions.policy import PermissionDisplayItem, PermissionRequest
from mato_loop_backend.providers.adapters import quota_fetcher
from mato_loop_backend.providers.quota import display_quota, read_quota, visible_quota_connection
from mato_loop_backend.providers.usage import account_token_usage, session_token_usage
from mato_loop_backend.settings import ToolExecutionPolicy, load_effective_ai
from mato_loop_backend.tools.access import allow
from mato_loop_backend.tools.actions import _SESSION_READ, ToolAction
from mato_loop_backend.tools.argument_errors import invalid_argument
from mato_loop_backend.tools.arguments import ToolArguments
from mato_loop_backend.tools.context import ToolContext
from mato_loop_backend.tools.contracts import ToolDefinition, ToolResult

_ACCOUNT_USAGE = ToolAction(
    "usage.read", "Eigenen kontoweiten Verbrauch lesen", category="read_sensitive", default=ToolExecutionPolicy.ASK,
)


class UsageArguments(ToolArguments):
    scope: Literal["session", "account"] = "session"
    period: Literal["7", "30", "365", "all"] | None = Field(
        default=None, description="Account only: rolling days (default 30) or all recorded usage.",
    )

    @model_validator(mode="after")
    def validate_period(self):
        if self.scope == "session" and self.period is not None:
            raise invalid_argument("Only account scope accepts a period.", field="period")
        return self

    @property
    def account_period(self) -> str:
        return self.period or "30"


def usage_permission(arguments: UsageArguments, context: ToolContext) -> PermissionRequest:
    if arguments.scope == "account":
        period = "Gesamter Zeitraum" if arguments.account_period == "all" else f"Letzte {arguments.account_period} Tage"
        return PermissionRequest(
            capability=_ACCOUNT_USAGE.capability, resource_type="account_usage",
            resource_scope=f"{context.session.user_id}:{arguments.account_period}",
            resource_display=f"Eigener Tokenverbrauch · {period}",
            action_kind="get_usage", risk_level="medium", title="Kontoweiten Verbrauch lesen?",
            summary="Der Agent möchte deinen Verbrauch über alle Sessions und das sichtbare Provider-Kontingent lesen.",
            display_items=(
                PermissionDisplayItem("Zeitraum", period),
                PermissionDisplayItem("Daten", "Eigener Verbrauch nach Provider, Modell und Zweck sowie sichtbares Kontingent"),
            ),
        )
    return PermissionRequest(
        capability=_SESSION_READ.capability, resource_type="session_usage", resource_scope=str(context.session.id),
        action_kind="get_usage", risk_level="low", title="Verbrauch anzeigen?",
        summary="Der Agent möchte Kontext, Tokenverbrauch mit Subagenten und verfügbares Provider-Kontingent lesen.",
    )


async def _get_usage(arguments: UsageArguments, context: ToolContext) -> ToolResult:
    from mato_loop_backend.sessions.service import provider_for_session, session_model_context

    if not await allow(context, usage_permission(arguments, context)):
        return ToolResult.error("permission.denied")
    db, session = context.db, context.session
    ai = await load_effective_ai(db, session.user_id)
    model = next((item for item in ai.models if item.id == context.model_id), None)
    if arguments.scope == "account":
        days = None if arguments.account_period == "all" else int(arguments.account_period)
        result = await account_token_usage(db, session.user_id, days)
        result["period"] = arguments.account_period
    else:
        result = await session_token_usage(db, session.id, session.user_id)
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
                if arguments.scope == "account":
                    result["quota"].update(providerId=str(provider.id), providerName=provider.name, shared=provider.owner_id is None)
    return ToolResult.json(result)


GET_USAGE = ToolDefinition(
    "get_usage",
    "Read session context and token usage including subagents, or scope=account for the user's own usage by provider, "
    "model and purpose across sessions. Both include the active provider's last known quota when visible. "
    "Use only on user request or when instructed by the active agent profile.",
    UsageArguments, _get_usage, group="sessions", label="Tokenverbrauch und Kontingent", icon="data_usage",
    actions=(_SESSION_READ, _ACCOUNT_USAGE),
    alternative_action_groups=(frozenset({_SESSION_READ.capability, _ACCOUNT_USAGE.capability}),),
)
