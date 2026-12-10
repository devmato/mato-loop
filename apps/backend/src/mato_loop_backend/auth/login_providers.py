from __future__ import annotations

import logging
from dataclasses import dataclass
from uuid import UUID

from cryptography.fernet import InvalidToken
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.auth.credentials import load_credential, read_credential
from mato_loop_backend.auth.entra import (
    PROVIDER_NAME,
    PROVIDER_TYPE,
    EntraAuthError,
    EntraConfiguration,
)
from mato_loop_backend.models import AuthenticationProvider

logger = logging.getLogger(__name__)

class EntraProviderSettings(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    tenant_id: UUID = Field(alias="tenantId")
    client_id: UUID = Field(alias="clientId")


@dataclass(frozen=True)
class LoginProviderType:
    name: str
    settings_model: type[BaseModel]


LOGIN_PROVIDER_TYPES = {
    PROVIDER_TYPE: LoginProviderType(name=PROVIDER_NAME, settings_model=EntraProviderSettings),
}
LOGIN_PROVIDER_CREDENTIAL_KIND = "login_provider"


async def provider_for_id(
    db: AsyncSession, provider_id: UUID, *, lock: bool = False
) -> AuthenticationProvider | None:
    query = select(AuthenticationProvider).where(AuthenticationProvider.id == provider_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    return await db.scalar(query)


async def provider_configuration(
    db: AsyncSession, provider: AuthenticationProvider
) -> EntraConfiguration:
    if provider.provider_type != PROVIDER_TYPE or not provider.credential_id:
        raise EntraAuthError
    credential = await load_credential(db, provider.credential_id, owner_id=None, populate_existing=True)
    if credential is None or credential.kind != LOGIN_PROVIDER_CREDENTIAL_KIND:
        raise EntraAuthError
    try:
        return EntraConfiguration(
            tenant_id=provider.configuration["tenantId"],
            client_id=provider.configuration["clientId"],
            client_secret=read_credential(credential)["clientSecret"],
        )
    except (InvalidToken, KeyError, ValidationError, ValueError) as exc:
        logger.warning("Login provider configuration is invalid: %s", type(exc).__name__)
        raise EntraAuthError from exc


def provider_option(provider: AuthenticationProvider) -> dict[str, str]:
    path = f"/api/auth/external/{provider.id}"
    return {
        "id": str(provider.id),
        "type": provider.provider_type,
        "name": provider.name,
        "signInUrl": f"{path}/login",
        "linkUrl": f"{path}/link",
    }
