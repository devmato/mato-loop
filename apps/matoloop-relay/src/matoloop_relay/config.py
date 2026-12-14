from pathlib import Path
from uuid import UUID

from pydantic import Field, HttpUrl, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class PublicRelayConfig(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MATO_RELAY_", extra="ignore")

    teams_enabled: bool = True
    managed_dir: Path | None = None
    public_url: HttpUrl | None = None
    oauth_public_origin: HttpUrl | None = None
    oauth_callback_url: HttpUrl | None = None

    @field_validator("oauth_public_origin", "oauth_callback_url", "managed_dir", "public_url", mode="before")
    @classmethod
    def empty_url(cls, value):
        return value or None

    def client_metadata(self) -> dict | None:
        origin, callback = self.oauth_public_origin, self.oauth_callback_url
        if origin is None and callback is None:
            return None
        return self.metadata_document(origin, callback)

    @staticmethod
    def metadata_document(origin: HttpUrl | None, callback: HttpUrl | None) -> dict:
        if (
            origin is None or callback is None
            or any(url.scheme != "https" or url.username is not None or url.password is not None
                   or url.query is not None or url.fragment is not None for url in (origin, callback))
            or origin.path != "/" or callback.path != "/api/mcp/oauth/callback"
        ):
            raise ValueError("Configure the relay HTTPS origin and the exact MatoLoop OAuth callback URL")
        return {
            "client_id": str(origin).rstrip("/") + "/mcp/oauth/client-metadata",
            "client_name": "MatoLoop",
            "redirect_uris": [str(callback)],
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        }


class TeamsRuntime(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MATO_TEAMS_", extra="ignore")

    app_id: UUID
    tenant_id: UUID
    spool_dir: Path = Path("/spool")
    max_spool_bytes: int = Field(default=256 * 1024 * 1024, ge=1024 * 1024)
    max_records: int = Field(default=2000, ge=20, le=100_000)
    matoloop_url: HttpUrl | None = None

    @property
    def pairing_origin(self) -> str | None:
        return str(self.matoloop_url).rstrip("/") if self.matoloop_url else None

    @field_validator("matoloop_url", mode="before")
    @classmethod
    def empty_matoloop_url(cls, value: str | None) -> str | None:
        return value or None

    @field_validator("matoloop_url")
    @classmethod
    def validate_matoloop_url(cls, url: HttpUrl | None) -> HttpUrl | None:
        if url is not None and (
            url.scheme != "https"
            or url.username is not None
            or url.password is not None
            or url.query is not None
            or url.fragment is not None
            or url.path not in {None, "/"}
        ):
            raise ValueError("Use the MatoLoop HTTPS origin without a path or credentials")
        return url


class RelayConfig(TeamsRuntime):
    client_secret_file: Path
    relay_token_file: Path

    def secrets(self) -> tuple[SecretStr, SecretStr]:
        client = self.client_secret_file.read_text().strip()
        token = self.relay_token_file.read_text().strip()
        if not client or len(token) < 43:
            raise ValueError("Configure a client secret and a relay token with at least 256 bits")
        return SecretStr(client), SecretStr(token)
