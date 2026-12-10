from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.auth.credentials import load_credential, store_credential
from mato_loop_backend.auth.entra import EntraAuthError
from mato_loop_backend.auth.login_providers import (
    LOGIN_PROVIDER_CREDENTIAL_KIND,
    LOGIN_PROVIDER_TYPES,
    LoginProviderType,
    provider_configuration,
)
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.models import AuthenticationProvider
from mato_loop_backend.security import require_admin

router = APIRouter(prefix="/login-providers", dependencies=[Depends(require_admin)])


class LoginProviderUpdate(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    configuration: dict[str, str]
    client_secret: SecretStr | None = Field(default=None, alias="clientSecret", max_length=4096)
    enabled: bool = False
    auto_create_users: bool = Field(default=False, alias="autoCreateUsers")


def _payload(
    provider_type: str, definition: LoginProviderType,
    provider: AuthenticationProvider | None, *, configured: bool = False,
) -> dict:
    configuration = provider.configuration if provider else {}
    keys = (field.alias or name for name, field in definition.settings_model.model_fields.items())
    return {
        "type": provider_type,
        "id": str(provider.id) if provider else None,
        "name": definition.name,
        "enabled": bool(provider and provider.enabled and configured),
        "configured": configured,
        "configuration": {
            key: configuration[key] for key in keys if isinstance(configuration.get(key), str)
        },
        "secretConfigured": bool(provider and provider.credential_id),
        "autoCreateUsers": bool(provider and provider.auto_create_users),
        "testUrl": f"/api/auth/external/{provider.id}/test" if provider else None,
    }


@router.get("")
async def list_login_providers(
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> dict:
    providers = []
    for provider_type, definition in LOGIN_PROVIDER_TYPES.items():
        provider = await db.scalar(
            select(AuthenticationProvider).where(AuthenticationProvider.provider_type == provider_type)
        )
        configured = False
        if provider and provider.credential_id:
            try:
                await provider_configuration(db, provider)
                configured = True
            except EntraAuthError:
                pass
        providers.append(_payload(provider_type, definition, provider, configured=configured))
    return {"localEnabled": True, "providers": providers}


@router.put("/{provider_type}")
async def update_login_provider(
    provider_type: str,
    payload: LoginProviderUpdate,
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> dict:
    definition = LOGIN_PROVIDER_TYPES.get(provider_type)
    if definition is None:
        raise ApiError(404, "resource.notFound")
    try:
        configuration = definition.settings_model.model_validate(payload.configuration)
    except ValidationError as exc:
        raise RequestValidationError(exc.errors(include_input=False)) from exc
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:provider_lock, 0))"),
        {"provider_lock": f"mato-loop-{provider_type}-provider"},
    )
    provider = await db.scalar(
        select(AuthenticationProvider)
        .where(AuthenticationProvider.provider_type == provider_type)
        .with_for_update()
    )
    if provider is None:
        provider = AuthenticationProvider(provider_type=provider_type, name=definition.name)
        db.add(provider)
    provider.name = definition.name
    provider.configuration = configuration.model_dump(mode="json", by_alias=True)
    provider.auto_create_users = payload.auto_create_users
    if payload.client_secret is not None:
        secret = payload.client_secret.get_secret_value().strip()
        if not secret:
            raise ApiError(422, "validation.required", field="clientSecret")
        credential = (
            await load_credential(db, provider.credential_id, owner_id=None)
            if provider.credential_id else None
        )
        if provider.credential_id and credential is None:
            raise ApiError(422, "auth.externalLoginFailed")
        if credential is not None and credential.kind != LOGIN_PROVIDER_CREDENTIAL_KIND:
            raise ApiError(422, "auth.externalLoginFailed")
        credential = await store_credential(
            db,
            owner_id=None,
            kind=LOGIN_PROVIDER_CREDENTIAL_KIND,
            label=definition.name,
            payload={"clientSecret": secret},
            credential=credential,
        )
        provider.credential_id = credential.id
    configured = False
    if provider.credential_id:
        try:
            await provider_configuration(db, provider)
            configured = True
        except EntraAuthError as exc:
            if payload.enabled:
                raise ApiError(422, "auth.externalLoginFailed") from exc
    if payload.enabled and not configured:
        raise ApiError(422, "validation.required", field="clientSecret")
    provider.enabled = payload.enabled
    await db.flush()
    result = _payload(provider_type, definition, provider, configured=configured)
    await db.commit()
    return result
