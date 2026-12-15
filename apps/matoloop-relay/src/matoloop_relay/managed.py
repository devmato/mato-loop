"""Single-owner relay. Configuration and queue revocation share one SQLite commit."""

import asyncio
import fcntl
import hashlib
import hmac
import logging
import os
import re
import secrets
import shutil
import sqlite3
from collections.abc import Callable
from contextlib import AsyncExitStack, asynccontextmanager, closing
from importlib.metadata import version
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic
from typing import Literal
from uuid import UUID, uuid4

from cryptography.fernet import Fernet
from fastapi import FastAPI, HTTPException, Request, Response
from matoloop_relay_protocol import MAX_BODY_BYTES
from matoloop_relay_protocol.webhooks import ROUTE
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, SecretStr, field_validator
from pydantic.alias_generators import to_camel

from .cli import ATTEMPTS, SOCKET, TTL, reply
from .config import PublicRelayConfig, TeamsRuntime
from .webhooks import initialize_queue, install_queue

logger = logging.getLogger(__name__)
TeamsFactory = Callable[[TeamsRuntime, SecretStr, SecretStr], FastAPI]
TOKEN = r"^[A-Za-z0-9_-]{43,1024}$"


class WireModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, alias_generator=to_camel, hide_input_in_errors=True,
    )


class Pair(WireModel):
    code: str = Field(repr=False, min_length=1, max_length=256)
    token: str = Field(repr=False, pattern=TOKEN)


class Route(WireModel):
    route: str = Field(pattern=f"^{ROUTE.pattern}$")
    auth: Literal["hmac", "bearer"]
    secret: str = Field(repr=False, min_length=32, max_length=4096, pattern=r"^[!-~]+$")


class Teams(WireModel):
    app_id: UUID
    tenant_id: UUID
    client_secret: str = Field(repr=False, min_length=1, max_length=4096, pattern=r"^[!-~]+$")
    relay_token: str = Field(repr=False, pattern=r"^[!-~]{43,1024}$")
    matoloop_url: HttpUrl | None

    @field_validator("matoloop_url")
    @classmethod
    def origin(cls, url):
        return TeamsRuntime.validate_matoloop_url(url)


class Snapshot(WireModel):
    callback_url: HttpUrl | None
    webhooks_enabled: bool
    routes: list[Route] = Field(max_length=4096)
    teams: Teams | None = None

    def active_routes(self) -> dict[str, Route]:
        return {r.route: r for r in self.routes} if self.webhooks_enabled else {}

    def validate_for(self, origin: HttpUrl, token_hash: bytes) -> None:
        if self.callback_url is not None:
            PublicRelayConfig.metadata_document(origin, self.callback_url)
        if len({r.route for r in self.routes}) != len(self.routes):
            raise ValueError("Duplicate webhook route")
        keys = [r.secret for r in self.routes]
        if self.teams:
            keys.extend([self.teams.client_secret, self.teams.relay_token])
        if len(set(keys)) != len(keys) or any(hmac.compare_digest(digest(k), token_hash) for k in keys):
            raise ValueError("Use independent credentials")


EMPTY = Snapshot(callbackUrl=None, webhooksEnabled=False, routes=[])


def digest(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


async def parse[T: WireModel](request: Request, model: type[T], limit: int) -> T:
    data = bytearray()
    try:
        async with asyncio.timeout(10):
            async for chunk in request.stream():
                if len(data) + len(chunk) > limit:
                    raise HTTPException(413)
                data.extend(chunk)
        return model.model_validate_json(data)
    except TimeoutError:
        raise HTTPException(408) from None
    except ValueError:
        # Never serialize validation errors: the rejected fields may be credentials.
        raise HTTPException(422) from None


class TeamsInstance:
    """Keep the SDK, its background tasks and outstanding requests bound to one spool."""

    def __init__(self, app: FastAPI, config: TeamsRuntime):
        self.app, self.config, self.spool = app, config, config.spool_dir
        self.stack = AsyncExitStack()
        self.requests: set[asyncio.Task] = set()

    async def close(self):
        for task in self.requests:
            task.cancel()
        await asyncio.gather(*self.requests, return_exceptions=True)
        await self.stack.aclose()

    async def serve(self, scope, receive, send):
        task = asyncio.create_task(self.app(scope, receive, send))
        self.requests.add(task)
        try:
            await task
        finally:
            self.requests.discard(task)


class Managed:
    def __init__(self, root: Path, origin: HttpUrl, factory: TeamsFactory):
        self.root, self.origin, self.factory = root, origin, factory
        self.private = root / "relay-state"
        self.database = self.private / "relay.sqlite3"
        self.lock = asyncio.Lock()
        self.pending: asyncio.StreamWriter | None = None
        self.code_hash = b""
        self.deadline = 0.0
        self.attempts = 0
        self.token_hash: bytes | None = None
        self.snapshot = EMPTY
        self.routes: dict[str, Route] = {}
        self.teams: TeamsInstance | None = None

    def finish_pairing(self, message: str, *, ok: bool = False):
        writer, self.pending = self.pending, None
        if writer is not None:
            reply(writer, message, ok=ok)
            writer.close()
        if self.token_hash is None:
            self.code_hash = b""

    def start_pairing(self, writer: asyncio.StreamWriter):
        self.finish_pairing("Code durch einen neuen Code ersetzt.")
        code = "-".join("".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789")
                                for _ in range(4)) for _ in range(3))
        self.pending = writer
        self.code_hash = digest(code)
        self.deadline = monotonic() + TTL
        self.attempts = ATTEMPTS
        reply(writer, f"MatoLoop Relay: {str(self.origin).rstrip('/')}\nEinmalcode: {code}\n"
              f"{TTL // 60} Minuten gültig, maximal {ATTEMPTS} Fehlversuche.\n"
              "Warte auf Kopplung … (Strg+C zum Abbrechen)")

    async def control(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        # Only the owner of the private state directory can connect to this socket.
        try:
            command = await asyncio.wait_for(reader.readline(), timeout=5)
            async with self.lock:
                if command == b"status\n":
                    active = [name for name, enabled in (
                        ("OAuth", self.snapshot.callback_url), ("Webhooks", self.snapshot.webhooks_enabled),
                        ("Microsoft Teams", self.snapshot.teams),
                    ) if enabled]
                    state = "Lokal gekoppelt" if self.token_hash else "Nicht gekoppelt"
                    if self.token_hash and self.pending:
                        state = "Bestätigung von MatoLoop ausstehend"
                    reply(writer, f"{str(self.origin).rstrip('/')}\n{state}\n"
                          f"Aktiv: {', '.join(active) or 'keine Weiterleitungen'}", ok=True)
                elif command == b"unpair\n":
                    await self.apply(EMPTY, revoke=True)
                    reply(writer, "Relay lokal getrennt.", ok=True)
                elif command == b"pair\n" and self.token_hash is None:
                    self.start_pairing(writer)
                else:
                    reply(writer, "Relay bereits gekoppelt oder Befehl ungültig.", ok=False)
            if self.pending is writer:
                # EOF cancels a pending code; a result closes the socket from our side.
                try:
                    await asyncio.wait_for(reader.read(1), timeout=TTL)
                except TimeoutError:
                    if self.pending is writer:
                        self.finish_pairing("Keine Bestätigung. Prüfe den Status in MatoLoop."
                                            if self.token_hash else "Code abgelaufen.")
        except (OSError, ValueError, HTTPException):
            logger.warning("Local relay control request failed")
        finally:
            if self.pending is writer:
                self.pending = None
                if self.token_hash is None:
                    self.code_hash = b""
            writer.close()

    def restore(self):
        self.private.mkdir(mode=0o700, exist_ok=True)
        if self.private.is_symlink() or self.database.is_symlink():
            raise ValueError("Use a private relay volume without symlinks")
        self.private.chmod(0o700)
        # Retire unbounded pre-CLI codes without affecting an existing owner.
        (self.root / "pairing-code").unlink(missing_ok=True)
        self.database.touch(mode=0o600, exist_ok=True)
        self.database.chmod(0o600)
        key_path = self.private / "credential.key"
        if key_path.is_symlink():
            raise ValueError("Invalid managed relay key path")
        if not key_path.exists():
            if self.database.stat().st_size:
                raise ValueError("Restore the original relay key with the database")
            with NamedTemporaryFile(dir=self.private, delete=False) as file:
                file.write(Fernet.generate_key())
                file.flush()
                os.fsync(file.fileno())
                os.replace(file.name, key_path)
        self.cipher = Fernet(key_path.read_bytes())
        initialize_queue(self.database)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS pairing (
                id INTEGER PRIMARY KEY CHECK(id=1), code BLOB NOT NULL, token BLOB,
                snapshot BLOB, spool TEXT)""")
            row = db.execute("SELECT code, token, snapshot, spool FROM pairing").fetchone()
            if row is None:
                db.execute("INSERT INTO pairing(id, code) VALUES(1, X'')")
                db.execute("DELETE FROM deliveries")
                return None
            self.code_hash, self.token_hash, raw, spool = row
            if self.token_hash is None:
                self.code_hash = b""
            self.snapshot = Snapshot.model_validate_json(self.cipher.decrypt(raw)) if raw else EMPTY
            self.routes = self.snapshot.active_routes()
            return UUID(spool) if spool else None

    @asynccontextmanager
    async def lifespan(self, _app):
        self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
        directory = os.open(self.root, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
            spool = self.restore()
            if self.snapshot.teams:
                self.teams = await self.start_teams(self.snapshot.teams, spool)
            self.prune_spools()
            path = self.private / SOCKET
            async with await asyncio.start_unix_server(self.control, path=path, limit=64):
                path.chmod(0o600)
                try:
                    yield
                finally:
                    self.finish_pairing("Relay wird beendet.")
                    path.unlink(missing_ok=True)
        finally:
            try:
                if self.teams:
                    await self.teams.close()
                    self.teams = None
            finally:
                os.close(directory)

    def prune_spools(self):
        for path in self.private.glob("teams-*"):
            if self.teams and path == self.teams.spool:
                continue
            if re.fullmatch(r"teams-[0-9a-f]{32}", path.name):
                shutil.rmtree(path)

    async def start_teams(self, settings: Teams, spool: UUID) -> TeamsInstance:
        config = TeamsRuntime(
            app_id=settings.app_id, tenant_id=settings.tenant_id,
            spool_dir=self.private / f"teams-{spool.hex}", matoloop_url=settings.matoloop_url,
        )
        app = self.factory(config, SecretStr(settings.client_secret), SecretStr(settings.relay_token))
        instance = TeamsInstance(app, config)
        await instance.stack.enter_async_context(app.router.lifespan_context(app))
        return instance

    def check(self, request: Request):
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if (scheme != "Bearer" or self.token_hash is None
                or not hmac.compare_digest(self.token_hash, digest(token))):
            raise HTTPException(401)

    def pair(self, value: Pair):
        token = digest(value.token)
        matches = hmac.compare_digest(self.code_hash, digest(value.code))
        if self.token_hash is not None:
            # Only the established owner may retry a lost response, even after restart.
            if not matches or not hmac.compare_digest(self.token_hash, token):
                raise HTTPException(401)
            return
        if self.pending is None or monotonic() >= self.deadline:
            self.finish_pairing("Code abgelaufen.")
            raise HTTPException(401)
        if not matches or token == self.code_hash:
            self.attempts -= 1
            if not self.attempts:
                self.finish_pairing("Zu viele Fehlversuche. Erzeuge einen neuen Code.")
            raise HTTPException(401)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE pairing SET code=?, token=?", (self.code_hash, token))
        self.token_hash = token
        reply(self.pending, "Code angenommen. Warte auf Bestätigung von MatoLoop …")

    def lookup(self, route: str):
        item = self.routes.get(route)
        if item is None:
            raise HTTPException(404)
        return item.auth, item.secret.encode(), item

    async def apply(self, desired: Snapshot, *, revoke: bool = False):
        if not revoke and desired == self.snapshot:
            return
        previous = candidate = self.teams
        routes = desired.active_routes()
        old, new = self.snapshot.teams, desired.teams
        same_identity = old and new and (old.app_id, old.tenant_id) == (new.app_id, new.tenant_id)
        rotate = same_identity and (old.client_secret, old.relay_token) != (new.client_secret, new.relay_token)
        try:
            if rotate:
                # The spool has an exclusive lock. Pause ingress while restarting the SDK.
                spool = UUID(previous.spool.name.removeprefix("teams-"))
                self.teams = None
                await previous.close()
                candidate = await self.start_teams(new, spool)
            elif not same_identity and new != old:
                candidate = await self.start_teams(new, uuid4()) if new else None
            # No await from queue invalidation through publication of the new snapshot.
            with closing(sqlite3.connect(self.database)) as db, db:
                db.execute("PRAGMA secure_delete=ON")
                if revoke:
                    db.execute("UPDATE pairing SET code=X'', token=NULL, snapshot=NULL, spool=NULL")
                    db.execute("DELETE FROM deliveries")
                else:
                    db.execute("UPDATE pairing SET snapshot=?, spool=?", (
                        self.cipher.encrypt(desired.model_dump_json(by_alias=True).encode()),
                        candidate.spool.name.removeprefix("teams-") if candidate else None,
                    ))
                    db.executemany("DELETE FROM deliveries WHERE route=?", [
                        (name,) for name, old in self.routes.items() if old != routes.get(name)
                    ])
        except Exception:
            if candidate is not None and candidate is not previous:
                await candidate.close()
            if rotate:
                self.teams = await self.start_teams(old, spool)
            self.prune_spools()
            logger.error("Failed to apply managed relay configuration")
            raise HTTPException(503) from None
        if revoke:
            self.code_hash, self.token_hash = b"", None
            self.finish_pairing("Kopplung abgebrochen.")
        if candidate:
            candidate.config.matoloop_url = new.matoloop_url
        self.snapshot, self.routes, self.teams = desired, routes, candidate
        if previous and candidate is not previous and not rotate:
            await previous.close()
            self.prune_spools()

    async def __call__(self, scope, receive, send):
        if self.teams is None:
            await Response(status_code=404)(scope, receive, send)
        else:
            await self.teams.serve(scope, receive, send)


def create_managed_app(public: PublicRelayConfig, factory: TeamsFactory) -> FastAPI:
    origin = TeamsRuntime.validate_matoloop_url(public.public_url)
    if origin is None or not public.managed_dir.is_absolute():
        raise ValueError("Managed mode requires an absolute directory and a public HTTPS origin")
    state = Managed(public.managed_dir, origin, factory)
    status = {"publicUrl": str(origin).rstrip("/"),
              "version": os.getenv("MATOLOOP_VERSION") or version("matoloop-relay")}
    app = FastAPI(title="MatoLoop Relay", docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=state.lifespan)

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.post("/manage/v1/pair")
    async def pair(request: Request):
        value = await parse(request, Pair, 4096)
        async with state.lock:
            state.pair(value)
        return status

    @app.put("/manage/v1/pair/confirm", status_code=204)
    async def confirm(request: Request):
        async with state.lock:
            state.check(request)
            state.finish_pairing("Relay erfolgreich gekoppelt und synchronisiert.", ok=True)
        return Response(status_code=204)

    @app.get("/manage/v1/status")
    async def get_status(request: Request):
        state.check(request)
        return status

    @app.delete("/manage/v1/pair", status_code=204)
    async def unpair(request: Request):
        async with state.lock:
            state.check(request)
            await state.apply(EMPTY, revoke=True)
        return Response(status_code=204)

    @app.put("/manage/v1/config", status_code=204)
    async def configure(request: Request):
        state.check(request)
        desired = await parse(request, Snapshot, MAX_BODY_BYTES)
        async with state.lock:
            state.check(request)
            try:
                desired.validate_for(origin, state.token_hash)
            except ValueError:
                raise HTTPException(422) from None
            await state.apply(desired)
        return Response(status_code=204)

    @app.get("/mcp/oauth/client-metadata")
    async def metadata(response: Response):
        if not state.snapshot.callback_url:
            raise HTTPException(404)
        response.headers["Cache-Control"] = "no-store"
        return PublicRelayConfig.metadata_document(origin, state.snapshot.callback_url)

    install_queue(app, state.database, state.lookup, state.check)
    app.mount("/", state)
    return app
