import asyncio
import json
import logging
import secrets
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import aclosing
from datetime import UTC, datetime, timedelta
from typing import Annotated, Self
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from pydantic.alias_generators import to_camel
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.agent.projection import ContextError
from mato_loop_backend.agent.run_contracts import AgentRunError
from mato_loop_backend.agent.run_support import (
    _model_for_id,
    _provider_for_model,
    _public_run_error,
)
from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.auth.sessions import hash_token, login_user, require_scoped_login
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.models import LoginSession, UserAccount
from mato_loop_backend.outlook import (
    OutlookAction,
    OutlookResult,
    OutlookStep,
    generate_outlook_text,
)
from mato_loop_backend.providers.base import ProviderError
from mato_loop_backend.security import require_user
from mato_loop_backend.settings import AgentRuntimeSettings, SettingsStore, load_effective_ai
from mato_loop_backend.settings.effective import load_effective_agent_profiles
from mato_loop_backend.settings.models import (
    AiSettings,
    LlmProviderConfig,
    ModelConfig,
    effective_model_pseudonymization,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/outlook")
Db = Annotated[AsyncSession, Depends(get_db_session)]
CookieUser = Annotated[UserAccount, Depends(require_user)]
Authorization = Annotated[str | None, Header()]


def _bearer(authorization: str | None) -> str:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise ApiError(401, "auth.notAuthenticated")
    return token.strip()


async def require_outlook_user(db: Db, authorization: Authorization = None) -> UserAccount:
    login = await require_scoped_login(db, _bearer(authorization), scope="outlook")
    return await login_user(db, login)


User = Annotated[UserAccount, Depends(require_outlook_user)]


class OutlookInput(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, extra="forbid")

    action: OutlookAction
    model_id: UUID | None = None
    agent_profile_id: UUID | None = None
    subject: str = Field(max_length=1024)
    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16000)]
    reply_instructions: str = Field(default="", max_length=1000)
    previous_draft: (
        Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16000)]
        | None
    ) = None
    allow_research: bool = True

    @model_validator(mode="after")
    def validate_revision(self) -> Self:
        if self.action == "revise_reply":
            if self.previous_draft is None or not self.reply_instructions.strip():
                raise ValueError("A revision needs the current draft and revision instructions")
        elif self.previous_draft is not None:
            raise ValueError("A previous draft is allowed only for a revision")
        return self


class OutlookModel(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    id: UUID
    name: str
    provider: str
    pseudonymization: bool
    supports_tools: bool


class OutlookAgentProfile(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    id: UUID
    name: str
    model_id: UUID | None


class OutlookModels(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    account_id: UUID
    default_id: UUID | None
    models: list[OutlookModel]
    default_agent_profile_id: UUID
    agent_profiles: list[OutlookAgentProfile]


def _outlook_provider(settings: AiSettings, model: ModelConfig | None) -> LlmProviderConfig | None:
    # Adaptive models are resolved only when a chat run starts; Outlook runs need a concrete model.
    provider = _provider_for_model(settings, model) if model else None
    return provider if provider is not None and provider.adapter_type != "adaptive" else None


def _profile_model_id(settings: AiSettings, profile_id: UUID) -> UUID | None:
    override = settings.profile_models.get(profile_id)
    model = _model_for_id(settings, override.model_id) if override else None
    return model.id if _outlook_provider(settings, model) else None


@router.post("/token")
async def outlook_connect(db: Db, user: CookieUser, response: Response) -> dict[str, str]:
    response.headers["Cache-Control"] = "no-store"
    token = secrets.token_urlsafe(48)
    expires_at = datetime.now(UTC) + timedelta(days=get_runtime_config().session_duration_days)
    db.add(
        LoginSession(
            user_id=user.id, token_hash=hash_token(token), scope="outlook", expires_at=expires_at
        )
    )
    await db.commit()
    return {"token": token}


@router.delete("/token", status_code=204)
async def outlook_disconnect(db: Db, authorization: Authorization = None) -> Response:
    await db.execute(
        delete(LoginSession).where(
            LoginSession.token_hash == hash_token(_bearer(authorization)),
            LoginSession.scope == "outlook",
        )
    )
    await db.commit()
    return Response(status_code=204)


@router.get("/models")
async def outlook_models(db: Db, user: User, response: Response) -> OutlookModels:
    response.headers["Cache-Control"] = "no-store"
    settings = await load_effective_ai(db, user.id)
    models = [
        OutlookModel(
            id=model.id,
            name=model.name or model.model_id,
            provider=provider.name,
            pseudonymization=effective_model_pseudonymization(provider, model),
            supports_tools=model.supports_tools,
        )
        for model in settings.models
        if (provider := _outlook_provider(settings, model)) is not None
    ]
    default_id = (
        settings.default_model_id
        if any(model.id == settings.default_model_id for model in models)
        else None
    )
    profiles = await load_effective_agent_profiles(db, user.id)
    return OutlookModels(
        account_id=user.id,
        default_id=default_id,
        models=models,
        default_agent_profile_id=profiles.default_profile_id,
        agent_profiles=[
            OutlookAgentProfile(
                id=profile.id, name=profile.name, model_id=_profile_model_id(settings, profile.id)
            )
            for profile in profiles.profiles
            if profile.enabled
        ],
    )


@router.post("/generate", response_model=OutlookResult)
async def outlook_generate(
    request: OutlookInput,
    db: Db,
    user: User,
    response: Response,
    accept: Annotated[str | None, Header()] = None,
) -> OutlookResult | StreamingResponse:
    response.headers["Cache-Control"] = "no-store"
    profiles = await load_effective_agent_profiles(db, user.id)
    profile_id = request.agent_profile_id or profiles.default_profile_id
    if not any(profile.id == profile_id and profile.enabled for profile in profiles.profiles):
        raise ApiError(409, "agentProfile.selectedUnavailable", field="agentProfileId")
    settings = await load_effective_ai(db, user.id)
    model = _model_for_id(
        settings,
        request.model_id or _profile_model_id(settings, profile_id) or settings.default_model_id,
    )
    provider = _outlook_provider(settings, model)
    if model is None or provider is None:
        raise ApiError(409, "provider.modelUnavailable")
    runtime = await SettingsStore.load(db, AgentRuntimeSettings)
    user_id = user.id

    async def generation() -> AsyncGenerator[OutlookStep | OutlookResult, None]:
        timeout = min(runtime.request_timeout_seconds, 60)
        deadline = asyncio.get_running_loop().time() + timeout
        try:
            async with aclosing(
                generate_outlook_text(
                    db,
                    user_id=user_id,
                    agent_profile_id=profile_id,
                    model=model,
                    provider=provider,
                    action=request.action,
                    subject=request.subject,
                    body=request.body,
                    reply_instructions=request.reply_instructions,
                    previous_draft=request.previous_draft,
                    allow_research=request.allow_research,
                    timeout=timeout,
                )
            ) as events:
                while True:
                    async with asyncio.timeout_at(deadline):
                        event = await anext(events, None)
                    if event is None or (isinstance(event, OutlookResult) and not event.text):
                        break
                    yield event
                    if isinstance(event, OutlookResult):
                        return
        except TimeoutError as exc:
            logger.warning("Outlook generation timed out")
            raise ApiError(504, "provider.timeout") from exc
        except (AgentRunError, ContextError, ProviderError) as exc:
            error = _public_run_error(exc)
            logger.warning("Outlook generation failed: %s", error.code)
            status = {"provider.rateLimited": 429, "provider.timeout": 504}.get(
                error.code, 502
            )
            raise ApiError(status, error.code, params=error.params) from exc
        logger.warning("Outlook generation returned no visible text")
        raise ApiError(502, "agent.emptyResponse")

    if "text/event-stream" in {value.strip() for value in (accept or "").split(",")}:

        async def stream() -> AsyncIterator[str]:
            try:
                async with aclosing(generation()) as events:
                    async for event in events:
                        data = (
                            {"result": event.model_dump(by_alias=True)}
                            if isinstance(event, OutlookResult)
                            else {"step": event}
                        )
                        yield f"data: {json.dumps(data, ensure_ascii=False)}\n\n"
            except ApiError as exc:
                yield f"data: {json.dumps({'error': exc.error.payload()})}\n\n"

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    async with aclosing(generation()) as events:
        async for event in events:
            if isinstance(event, OutlookResult):
                return event
    raise ApiError(502, "agent.emptyResponse")
