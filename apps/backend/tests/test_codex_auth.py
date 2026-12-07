from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.models import Credential
from mato_loop_backend.providers.codex import auth as codex_auth


@pytest.mark.parametrize(("reconnected", "account_changed"), [(False, False), (True, False), (False, True)])
async def test_refresh_codex_credential_persists_rotated_token(monkeypatch, reconnected, account_changed) -> None:
    credential = Credential(
        id=uuid4(),
        kind="codex-oauth",
        label="Codex",
        encrypted_payload=b"encrypted",
        metadata_json={"accountId": "account"},
    )
    db = AsyncMock(spec=AsyncSession)
    db.get.return_value = credential
    db.scalar.return_value = None if reconnected else credential
    current = {"access": "old", "refresh": "refresh", "account_id": "account"}
    refreshed = {"access": "new", "refresh": "refresh", "account_id": "other" if account_changed else "account"}
    monkeypatch.setattr(codex_auth, "read_credential", lambda _credential: current)
    monkeypatch.setattr(
        codex_auth.codex_oauth,
        "refresh_token",
        AsyncMock(return_value=refreshed),
    )
    store = AsyncMock()
    monkeypatch.setattr(codex_auth, "store_credential", store)

    if reconnected:
        with pytest.raises(codex_auth.ProviderError, match="credential changed"):
            await codex_auth.refresh_codex_credential(db, credential, owner_id=None)
        store.assert_not_awaited()
        return

    assert (
        await codex_auth.refresh_codex_credential(db, credential, owner_id=None)
        == refreshed
    )

    metadata = {"accountId": "account"}
    if account_changed:
        metadata = store.await_args.kwargs["metadata"]
        assert metadata["accountId"] == "other" and metadata["quotaRevision"]
    store.assert_awaited_once_with(
        db,
        owner_id=None,
        kind="codex-oauth",
        label="Codex",
        payload=refreshed,
        metadata=metadata,
        credential=credential,
    )
    db.commit.assert_awaited_once()
