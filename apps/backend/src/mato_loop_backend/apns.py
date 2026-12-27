from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import stat
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.fernet import InvalidToken
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from curl_cffi import AsyncSession as CurlSession
from curl_cffi import CurlHttpVersion, CurlOpt, CurlSslVersion
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.auth.credentials import load_credential, read_credential, store_credential
from mato_loop_backend.config import get_runtime_config
from mato_loop_backend.db.session import AsyncSessionFactory
from mato_loop_backend.models import Credential, LoginSession, NativePushSubscription, UserAccount
from mato_loop_backend.push_content import (
    Snapshot,
    notice_snapshot,
    request_snapshot,
    siri_snapshot,
)
from mato_loop_backend.security import CredentialCipher
from mato_loop_backend.sessions.presence import push_pause_remaining
from mato_loop_backend.settings import SettingsStore
from mato_loop_backend.settings.models import SettingsDocument
from mato_loop_backend.web_push import WebPushSessionTarget, WebPushTarget

logger = logging.getLogger(__name__)
ApnsEnvironment = Literal["sandbox", "production"]
_ENDPOINTS = {
    "sandbox": "https://api.sandbox.push.apple.com",
    "production": "https://api.push.apple.com",
}
_TOKEN_PATTERN = re.compile(r"(?:[0-9a-fA-F]{2}){1,256}")


class NativePushSubscriptionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    token: SecretStr
    environment: ApnsEnvironment
    preview_key: SecretStr | None = Field(default=None, alias="previewKey")
    interactive: bool = False

    @field_validator("preview_key")
    @classmethod
    def validate_key(cls, key: SecretStr | None) -> SecretStr | None:
        if key is not None:
            value = key.get_secret_value()
            if len(value) != 44 or len(base64.b64decode(value, validate=True)) != 32:
                raise ValueError("expected a 256-bit preview key")
        return key

    @field_validator("token")
    @classmethod
    def normalize_token(cls, token: SecretStr) -> SecretStr:
        value = token.get_secret_value()
        if not _TOKEN_PATTERN.fullmatch(value):
            raise ValueError("expected a hexadecimal APNs device token")
        return SecretStr(value.lower())


class ApnsSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True, frozen=True)

    enabled: bool = False
    environment: ApnsEnvironment = "sandbox"
    team_id: Annotated[str, Field(pattern=r"^[A-Z0-9]{10}$")]
    key_id: Annotated[str, Field(pattern=r"^[A-Z0-9]{10}$")]
    topic: Annotated[str, Field(max_length=255, pattern=r"^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")]


class StoredApnsSettings(SettingsDocument):
    settings_key = "native-push"
    settings: ApnsSettings
    credential_id: UUID


ApnsSource = Literal["web", "file", "none"]
_KEY_KIND = "apns_signing_key"
MAX_APNS_KEY_BYTES = 4096


@dataclass(frozen=True)
class ApnsConfiguration:
    settings: ApnsSettings | None = None
    key: ec.EllipticCurvePrivateKey | None = field(default=None, repr=False)
    invalid: bool = False
    source: ApnsSource = "none"

    @property
    def available(self) -> bool:
        return bool(self.settings and self.settings.enabled and self.key is not None)


def _parse_key(data: bytes) -> ec.EllipticCurvePrivateKey:
    if len(data) > MAX_APNS_KEY_BYTES:
        raise ValueError("Oversized APNs signing key")
    key = serialization.load_pem_private_key(data, None)
    if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ValueError("APNs requires a P-256 signing key")
    return key


def load_apns_configuration() -> ApnsConfiguration:
    """Read operator-owned files from the backend-only secrets directory."""
    secrets_dir = get_runtime_config().secrets_dir
    try:
        settings = ApnsSettings.model_validate_json((secrets_dir / "apns.json").read_bytes())
    except FileNotFoundError:
        return ApnsConfiguration()
    except (ValueError, OSError):
        return ApnsConfiguration(invalid=True, source="file")
    try:
        path = secrets_dir / "apns.p8"
        details = path.lstat()
        if not stat.S_ISREG(details.st_mode) or details.st_mode & 0o077 or details.st_size > MAX_APNS_KEY_BYTES:
            raise ValueError("APNs signing key must be a private regular file")
        key = _parse_key(path.read_bytes())
    except (ValueError, OSError, TypeError, UnsupportedAlgorithm):
        return ApnsConfiguration(settings=settings, invalid=True, source="file")
    return ApnsConfiguration(settings, key, source="file")


async def _signing_credential(db: AsyncSession, stored: StoredApnsSettings) -> Credential | None:
    credential = await load_credential(db, stored.credential_id, owner_id=None, populate_existing=True)
    return credential if credential and credential.kind == _KEY_KIND else None


def _read_key(credential: Credential | None, key_id: str) -> ec.EllipticCurvePrivateKey | None:
    if credential is None:
        return None
    try:
        payload = read_credential(credential)
        if payload.get("key_id") == key_id and isinstance(payload.get("pem"), str):
            return _parse_key(payload["pem"].encode("ascii"))
    except (InvalidToken, ValueError, OSError, TypeError, UnsupportedAlgorithm):
        logger.warning("Cannot read the stored APNs signing key")
    return None


async def effective_apns_configuration(db: AsyncSession) -> ApnsConfiguration:
    # Only absence permits fallback. Disabled or broken overrides must never reactivate files.
    try:
        stored = await SettingsStore.load_optional(db, StoredApnsSettings)
    except ValidationError:
        return ApnsConfiguration(invalid=True, source="web")
    if stored is None:
        return load_apns_configuration()
    key = _read_key(await _signing_credential(db, stored), stored.settings.key_id)
    return ApnsConfiguration(stored.settings, key, invalid=key is None, source="web")


class InvalidApnsKey(ValueError):
    pass


async def save_apns_configuration(db: AsyncSession, settings: ApnsSettings, upload: bytes | None) -> None:
    try:
        stored = await SettingsStore.load_optional(db, StoredApnsSettings, for_update=True)
    except ValidationError:
        stored = None
    credential = await _signing_credential(db, stored) if stored else None
    if upload is None:
        if credential is None or _read_key(credential, settings.key_id) is None:
            raise InvalidApnsKey
    else:
        try:
            key = _parse_key(upload)
        except (ValueError, TypeError, UnsupportedAlgorithm):
            raise InvalidApnsKey from None
        pem = key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
        )
        header, *body, footer = upload.strip().splitlines()
        if not (pem.startswith(header + b"\n") and pem.endswith(b"\n" + footer + b"\n")) or any(
            line.startswith(b"-----") for line in body
        ):
            raise InvalidApnsKey
        credential = await store_credential(
            db, owner_id=None, kind=_KEY_KIND, label="APNs", credential=credential,
            payload={"key_id": settings.key_id, "pem": pem.decode("ascii")},
        )
    await SettingsStore.save(db, StoredApnsSettings(settings=settings, credential_id=credential.id))


def _b64url(data: bytes) -> bytes:
    return base64.urlsafe_b64encode(data).rstrip(b"=")


@dataclass(frozen=True)
class _ProviderToken:
    identity: tuple[str, str, bytes]
    issued_at: int
    value: str = field(repr=False)


_provider_token: _ProviderToken | None = None


def _signed_provider_token(settings: ApnsSettings, key: ec.EllipticCurvePrivateKey) -> str:
    global _provider_token
    now = int(time.time())
    identity = (settings.team_id, settings.key_id, key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.CompressedPoint,
    ))
    cached = _provider_token
    if cached is not None and cached.identity == identity and 0 <= now - cached.issued_at < 50 * 60:
        return cached.value
    header = _b64url(json.dumps({"alg": "ES256", "kid": settings.key_id}).encode())
    claims = _b64url(json.dumps({"iss": settings.team_id, "iat": now}).encode())
    message = header + b"." + claims
    r, s = decode_dss_signature(key.sign(message, ec.ECDSA(hashes.SHA256())))
    value = (message + b"." + _b64url(r.to_bytes(32, "big") + s.to_bytes(32, "big"))).decode()
    _provider_token = _ProviderToken(identity, now, value)
    return value


def _token_hash(cipher: CredentialCipher, token: str) -> str:
    return cipher.derive_key(b"apns-device-token:" + token.encode("ascii")).hex()


def _active_subscriptions(user_id: UUID, settings: ApnsSettings):
    return (
        select(NativePushSubscription)
        .join(LoginSession, LoginSession.id == NativePushSubscription.login_session_id)
        .join(UserAccount, UserAccount.id == LoginSession.user_id)
        .where(
            UserAccount.id == user_id,
            UserAccount.is_active.is_(True),
            LoginSession.scope == "browser",
            LoginSession.expires_at > func.now(),
            NativePushSubscription.environment == settings.environment,
            NativePushSubscription.topic == settings.topic,
        )
    )


def _payload(*, subscription_id: UUID, silent: bool, test: bool) -> dict:
    aps: dict = {
        "alert": {
            "title": "MatoLoop",
            "body": "Dies ist eine Testbenachrichtigung." if test else "Du hast eine neue Benachrichtigung.",
        },
    }
    if not silent:
        aps["sound"] = "default"
    return {
        "aps": aps,
        "subscriptionId": str(subscription_id),
    }


@dataclass(frozen=True)
class PreparedNativePush:
    user_id: UUID
    settings: ApnsSettings
    key: ec.EllipticCurvePrivateKey = field(repr=False)
    subscription_ids: tuple[UUID, ...]


@dataclass(frozen=True)
class NativePushResult:
    attempted: int = 0
    accepted: int = 0
    deferred: bool = False


class NativePushService:
    @staticmethod
    async def send_siri_reply(
        user_id: UUID, device: UUID, session_id: UUID, result_id: UUID, *, notice: bool = False,
    ) -> None:
        delivery = await NativePushService.prepare_delivery(user_id)
        if delivery is None or device not in delivery.subscription_ids:
            return
        direct = PreparedNativePush(user_id, delivery.settings, delivery.key, (device,))
        await NativePushService.send(direct, WebPushSessionTarget(type="session", sessionId=session_id),
                                     siri_result=result_id, siri_notice=notice)

    @staticmethod
    async def register(
        db: AsyncSession, *, login: LoginSession, subscription: NativePushSubscriptionInput,
        settings: ApnsSettings,
    ) -> UUID:
        # Serialize registrations, including a device moving between accounts. This lock
        # covers database work only; it is never held across Apple network requests.
        await db.execute(select(func.pg_advisory_xact_lock(0x41504E53, 1)))
        cipher = CredentialCipher()
        token = subscription.token.get_secret_value()
        token_hash = _token_hash(cipher, token)
        # Keep the stable device ID, but invalidate responses to earlier sends.
        registered_at = datetime.now(UTC)
        encrypted = cipher.encrypt({
            "token": token, "interactive": subscription.interactive,
            "previewKey": subscription.preview_key.get_secret_value() if subscription.preview_key else None,
        })
        existing = await db.scalar(update(NativePushSubscription).where(
            NativePushSubscription.login_session_id == login.id,
            NativePushSubscription.environment == subscription.environment,
            NativePushSubscription.topic == settings.topic,
            NativePushSubscription.token_hash == token_hash,
        ).values(registered_at=registered_at, encrypted_token=encrypted).returning(NativePushSubscription.id))
        if existing is not None:
            return existing
        await db.execute(delete(NativePushSubscription).where(
            NativePushSubscription.login_session_id == login.id,
            NativePushSubscription.environment == subscription.environment,
        ))
        values = dict(
            id=uuid4(), login_session_id=login.id, topic=settings.topic,
            environment=subscription.environment, token_hash=token_hash,
            encrypted_token=encrypted, registered_at=registered_at,
        )
        result = await db.execute(insert(NativePushSubscription).values(**values).on_conflict_do_update(
            constraint="uq_native_push_token",
            set_=values,
        ).returning(NativePushSubscription.id))
        return result.scalar_one()

    @staticmethod
    async def remove(
        db: AsyncSession, *, login: LoginSession, subscription: NativePushSubscriptionInput,
    ) -> None:
        token_hash = _token_hash(CredentialCipher(), subscription.token.get_secret_value())
        await db.execute(delete(NativePushSubscription).where(
            NativePushSubscription.login_session_id == login.id,
            NativePushSubscription.environment == subscription.environment,
            NativePushSubscription.token_hash == token_hash,
        ))

    @staticmethod
    async def prepare_delivery(
        user_id: UUID, config: ApnsConfiguration | None = None,
    ) -> PreparedNativePush | None:
        try:
            async with AsyncSessionFactory() as db:
                if config is None:
                    config = await effective_apns_configuration(db)
                if not config.available or config.settings is None or config.key is None:
                    return None
                ids = tuple(await db.scalars(_active_subscriptions(user_id, config.settings).with_only_columns(
                    NativePushSubscription.id,
                )))
            if ids:
                return PreparedNativePush(user_id, config.settings, config.key, ids)
        except Exception:
            logger.warning("Native Push delivery could not be prepared")
        return None

    @staticmethod
    async def send(
        delivery: PreparedNativePush, target: WebPushTarget | None, *, silent: bool = False,
        test: bool = False, notices: set[UUID] | None = None, requests: set[UUID] | None = None,
        siri_result: UUID | None = None, siri_notice: bool = False, sync: bool = False,
        ios_session: UUID | None = None,
    ) -> NativePushResult:
        try:
            snapshot = None
            badge = 0
            if notices or requests or siri_result:
                from mato_loop_backend.notifications import NotificationService

                async with AsyncSessionFactory() as db:
                    if siri_result:
                        if len(delivery.subscription_ids) != 1 or not isinstance(target, WebPushSessionTarget):
                            return NativePushResult()
                        snapshot = await siri_snapshot(db, delivery.user_id, target.session_id, siri_result,
                                                       notice=siri_notice)
                    elif notices:
                        snapshot = await notice_snapshot(db, delivery.user_id, notices)
                    else:
                        session_id = target.session_id if isinstance(target, WebPushSessionTarget) else None
                        snapshot = await request_snapshot(db, delivery.user_id, requests, session_id=session_id)
                    if not snapshot:
                        return NativePushResult()
                    badge = await NotificationService.unread_count(db, delivery.user_id)
            cipher = CredentialCipher()
            jwt = _signed_provider_token(delivery.settings, delivery.key)
            headers = {
                "authorization": f"bearer {jwt}",
                "apns-topic": delivery.settings.topic,
                "apns-push-type": "alert",
                "apns-priority": "10",
                "apns-expiration": str(int(time.time()) + 300) if notices and not (test or sync or siri_result) else "0",
            }
            if sync:
                headers.update({"apns-push-type": "background", "apns-priority": "5",
                                "apns-expiration": str(int(time.time()) + 15 * 60),
                                "apns-collapse-id": "matoloop-state"})
            async with CurlSession(
                http_version=CurlHttpVersion.V2_PRIOR_KNOWLEDGE, allow_redirects=False,
                trust_env=False, verify=True, timeout=10, max_clients=4, discard_cookies=True,
                curl_options={CurlOpt.PROXY: b"", CurlOpt.SSLVERSION: CurlSslVersion.TLSv1_2},
            ) as client:
                slots = asyncio.Semaphore(4)

                async def send_one(item_id: UUID) -> NativePushResult:
                    async with slots:
                        return await NativePushService._deliver_one(
                            client, delivery, item_id, cipher, headers,
                            _payload(subscription_id=item_id, silent=silent, test=test), target=target,
                            test=test, snapshot=snapshot, badge=badge, siri_reply=siri_result is not None,
                            ios_session=ios_session,
                        )

                results = await asyncio.gather(*(send_one(item_id) for item_id in delivery.subscription_ids))
            return NativePushResult(sum(item.attempted for item in results), sum(item.accepted for item in results),
                                    any(item.deferred for item in results))
        except Exception:
            # Transport exception strings may contain a device token in the URL.
            logger.warning("Native Push delivery failed")
            return NativePushResult()

    @staticmethod
    async def _deliver_one(
        client: CurlSession, delivery: PreparedNativePush, item_id: UUID, cipher: CredentialCipher,
        headers: dict, payload: dict, *, target: WebPushTarget | None = None, test: bool = False,
        snapshot: Snapshot | None = None, badge: int = 0, siri_reply: bool = False,
        ios_session: UUID | None = None,
    ) -> NativePushResult:
        attempted = 0
        try:
            # Re-read ownership and registration generation at send time, not at batch creation.
            async with AsyncSessionFactory() as db:
                subscription = await db.scalar(_active_subscriptions(delivery.user_id, delivery.settings).where(
                    NativePushSubscription.id == item_id,
                ))
            if subscription is None:
                return NativePushResult()
            registration = cipher.decrypt(subscription.encrypted_token)
            token = registration.get("token")
            sync = headers.get("apns-push-type") == "background"
            if sync:
                if not registration.get("interactive"):
                    return NativePushResult()
                payload = {"aps": {"content-available": 1}, "subscriptionId": str(item_id), "sync": True}
            elif snapshot and registration.get("interactive"):
                snapshot.enrich(payload, cipher, registration.get("previewKey"), badge,
                                target=target.model_dump(mode="json", by_alias=True, exclude_none=True) if target else None)
            if not isinstance(token, str) or not _TOKEN_PATTERN.fullmatch(token):
                raise ValueError("invalid stored APNs device token")
            # Registration lookup and the concurrency limit can both outlive the focus check.
            if not isinstance(target, WebPushSessionTarget) or target.session_id != ios_session:
                ios_session = None
            if not (test or siri_reply or sync) and push_pause_remaining(delivery.user_id, ios_session):
                return NativePushResult(deferred=True)
            attempted = 1
            response = await client.post(
                f"{_ENDPOINTS[delivery.settings.environment]}/3/device/{token}", headers=headers, json=payload,
            )
            if response.http_version != CurlHttpVersion.V2_0:
                raise ValueError("APNs did not negotiate HTTP/2")
            if response.status_code == 200:
                return NativePushResult(attempted=1, accepted=1)
            if response.status_code in (400, 410):
                _error = response.json()
                if isinstance(_error, dict):
                    reason = _error.get("reason")
                    timestamp = _error.get("timestamp")
                    invalid = response.status_code == 400 and reason == "BadDeviceToken"
                    unregistered = (
                        response.status_code == 410 and reason in ("Unregistered", "ExpiredToken")
                        and type(timestamp) is int
                        and timestamp >= int(subscription.registered_at.timestamp() * 1000)
                    )
                    if invalid or unregistered:
                        async with AsyncSessionFactory() as db:
                            await db.execute(delete(NativePushSubscription).where(
                                NativePushSubscription.id == item_id,
                                NativePushSubscription.registered_at == subscription.registered_at,
                            ))
                            await db.commit()
            logger.warning("APNs request not accepted (HTTP %d)", response.status_code)
        except Exception:
            logger.warning("Native Push device delivery failed")
        return NativePushResult(attempted=attempted)
