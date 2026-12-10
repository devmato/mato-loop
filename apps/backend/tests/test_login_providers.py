from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi.exceptions import RequestValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api.routes import login_providers
from mato_loop_backend.auth.credentials import CredentialCipher
from mato_loop_backend.models import AuthenticationProvider, Credential


async def test_provider_settings_encrypt_secret_without_returning_it(tmp_path, monkeypatch):
    cipher = CredentialCipher(tmp_path / "credential.key")
    monkeypatch.setattr("mato_loop_backend.auth.credentials.CredentialCipher", lambda: cipher)
    credential = Credential(
        id=uuid4(), user_id=None, kind="login_provider", label="Microsoft 365",
        encrypted_payload=cipher.encrypt({"clientSecret": "old"}),
    )
    provider = AuthenticationProvider(
        id=uuid4(), provider_type="entra", name="Microsoft 365",
        credential_id=credential.id, configuration={}, enabled=False, auto_create_users=False,
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalar.return_value = provider
    db.get.return_value = credential
    secret = "new-secret"

    response = await login_providers.update_login_provider(
        "entra",
        login_providers.LoginProviderUpdate(
            configuration={"tenantId": str(uuid4()), "clientId": str(uuid4())},
            clientSecret=secret, enabled=True
        ),
        db,
    )

    assert secret not in str(response)
    assert secret.encode() not in credential.encrypted_payload
    assert cipher.decrypt(credential.encrypted_payload)["clientSecret"] == secret
    assert response["enabled"] is True


def test_login_provider_admin_routes_require_admin():
    assert any(
        dependency.call.__name__ == "require_admin"
        for dependency in login_providers.router.routes[0].dependant.dependencies
    )


async def test_provider_settings_reject_unknown_configuration_fields():
    db = AsyncMock(spec=AsyncSession)
    with pytest.raises(RequestValidationError):
        await login_providers.update_login_provider(
            "entra",
            login_providers.LoginProviderUpdate(
                configuration={"tenantId": str(uuid4()), "clientId": str(uuid4()), "unexpected": "value"}
            ),
            db,
        )
    db.execute.assert_not_awaited()
