from __future__ import annotations

import asyncio
import base64
import errno
import hashlib
import json
import zipfile
from io import SEEK_END
from pathlib import PurePosixPath
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, File, Header, Query, Request, UploadFile, status
from fastapi.responses import Response, StreamingResponse
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mato_loop_backend.api import copy_jobs, file_content
from mato_loop_backend.api.errors import ApiError
from mato_loop_backend.api.workspace_service import (
    _SHA256_RE,
    FileScope,
    _agent_context,
    _agent_request,
    _clear_context_grants,
    _context_error,
    _file_context,
    _FileContext,
    _join_path,
    _normalize_agent_path,
    _prepare_mutation,
    _require_agent_operations,
    _session_context,
    _session_root,
    _stream_file,
    _write_destination,
    _write_session,
)
from mato_loop_backend.db.session import get_db_session
from mato_loop_backend.execution import (
    MAX_TRANSFER_BYTES,
    ExecutionClient,
    ExecutionClientError,
    TransferError,
    stream_ticket,
    transfer_tickets,
)
from mato_loop_backend.execution.client import ExecutionResult
from mato_loop_backend.execution.paths import parent as computer_parent
from mato_loop_backend.execution.provisioning import allowed_agents
from mato_loop_backend.execution.relay import relays
from mato_loop_backend.files.adapters import SessionStorageAdapter, StorageAdapter, copy_file
from mato_loop_backend.files.archives import (
    ArchiveEntry,
    ArchivePage,
    FileArchiveError,
    create_zip_archive,
)
from mato_loop_backend.files.computer import ComputerStorage
from mato_loop_backend.files.service import (
    MAX_EDITABLE_TEXT_BYTES,
    FileRoot,
    RootFileError,
    RootFileService,
    validate_upload_filename,
)
from mato_loop_backend.files.vfs import MAX_VFS_BYTES, rebase_directories
from mato_loop_backend.integrations.openscad.adapter import (
    OpenScadConfig,
    OpenScadRenderArguments,
    export_artifact,
    render_project,
    validate_binary_stl,
    validate_off,
)
from mato_loop_backend.media.attachments import (
    MAX_FILE_ATTACHMENT_BYTES,
    AttachmentError,
    image_mime_type,
    validate_image,
)
from mato_loop_backend.media.svg import MAX_SAFE_SVG_BYTES, validate_svg
from mato_loop_backend.models import ChatSession, ExecutionAgent, Message, UserAccount
from mato_loop_backend.security import hash_token, require_user
from mato_loop_backend.sessions.serialization import public_file_actions
from mato_loop_backend.sessions.state import deleted_session_clause
from mato_loop_backend.settings import (
    GeneralSettings,
    InstanceLimits,
    SettingsStore,
    load_effective_integrations,
)

router = APIRouter(prefix="/workspace")
_validate_svg = validate_svg

MAX_TEXT_PREVIEW_BYTES = MAX_EDITABLE_TEXT_BYTES
_STL_PREVIEW_BYTES = MAX_FILE_ATTACHMENT_BYTES
_IMAGE_SUFFIXES = file_content.IMAGE_SUFFIXES
_MARKDOWN_SUFFIXES = file_content.MARKDOWN_SUFFIXES
_AUDIO_MIME_TYPES = file_content.AUDIO_MIME_TYPES
_VIDEO_MIME_TYPES = {
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
}
_FILE_RESPONSE_HEADERS = file_content.FILE_RESPONSE_HEADERS
_SVG_RESPONSE_HEADERS = file_content.SVG_RESPONSE_HEADERS


class CreateDirectoryRequest(BaseModel):
    parent: str = "."
    name: str = Field(min_length=1, max_length=255)


class GitChangedFile(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    path: str = Field(min_length=1, max_length=4096)
    status: Literal["added", "modified", "deleted"]
    additions: int | None = Field(ge=0)
    deletions: int | None = Field(ge=0)

    @field_validator("path")
    @classmethod
    def relative_path(cls, value: str) -> str:
        parts = value.split("/")
        if (
            "\\" in value or any(part in {"", ".", "..", ".git"} for part in parts)
            or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in value)
            or (len(value) > 1 and value[1] == ":")
        ):
            raise ValueError("Git paths must be normalized relative paths")
        return value


class GitChangesResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    repository: str | None = Field(max_length=4096)
    files: list[GitChangedFile] = Field(max_length=500)
    truncated: bool

    @field_validator("repository")
    @classmethod
    def absolute_repository(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                return _normalize_agent_path(value)
            except ApiError as exc:
                raise ValueError("Git repository must be an absolute path") from exc
        return value


class GitFileDiffResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    repository: str = Field(min_length=1, max_length=4096)
    file: GitChangedFile
    before: str = Field(max_length=262_144)
    after: str = Field(max_length=262_144)
    reason: Literal["binary", "tooLarge", "unsupported"] | None


def _validate_git_file(file: str) -> str:
    try:
        return GitChangedFile.relative_path(file)
    except ValueError as exc:
        raise ApiError(400, "file.invalidPath") from exc


@router.get("/git-changes", response_model=GitChangesResponse | GitFileDiffResponse)
async def get_git_changes(
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    session_id: Annotated[UUID, Query()],
    execution_agent_id: Annotated[UUID | None, Query()] = None,
    current_directory: Annotated[str | None, Query(max_length=4096)] = None,
    file: Annotated[str | None, Query(min_length=1, max_length=4096)] = None,
) -> GitChangesResponse | GitFileDiffResponse:
    if file is not None:
        _validate_git_file(file)
    context = await _file_context(
        FileScope.FILESYSTEM, session_id, user, db,
        execution_agent_id=execution_agent_id, current_directory=current_directory,
    )
    _require_agent_operations(context, "git.changes")
    if not context.current_directory:
        raise ApiError(400, "file.workspaceNotSelected")
    arguments = {"path": _normalize_agent_path(context.current_directory)}
    if file is not None:
        arguments["file"] = file
    # The validated context contains no ORM state needed by the remote request.
    await db.rollback()
    result = await _agent_request(context, "git.changes", arguments, timeout=60)
    try:
        if file is None:
            return GitChangesResponse.model_validate(result)
        parsed = GitFileDiffResponse.model_validate(result)
        _normalize_agent_path(parsed.repository)
        if parsed.file.path != file:
            raise ValueError("Agent returned a different Git file")
        return parsed
    except (ValidationError, ValueError, ApiError) as exc:
        raise ApiError(502, "executionAgent.protocolError") from exc


GitReviewRevision = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
GitCommitId = Annotated[str, Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")]


class GitCommitSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: GitCommitId
    author: str = Field(max_length=300)
    date: str = Field(max_length=40)
    subject: str = Field(max_length=1000)


class GitHistoryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    repository: str | None = Field(max_length=4096)
    refs: list[Annotated[str, Field(max_length=1024, pattern=r"^refs/(?:heads|remotes)/.+$")]] = Field(max_length=500)
    commits: list[GitCommitSummary] = Field(max_length=40)
    more: bool


@router.get("/git-history", response_model=GitHistoryResponse | GitChangesResponse | GitFileDiffResponse)
async def get_git_history(
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    session_id: Annotated[UUID, Query()],
    ref: Annotated[str, Query(min_length=1, max_length=1024)] = "HEAD",
    offset: Annotated[int, Query(ge=0)] = 0,
    commit: Annotated[str | None, Query(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")] = None,
    file: Annotated[str | None, Query(min_length=1, max_length=4096)] = None,
) -> GitHistoryResponse | GitChangesResponse | GitFileDiffResponse:
    if file is not None:
        _validate_git_file(file)
        if commit is None:
            raise ApiError(400, "validation.required", field="commit")
    context = await _file_context(FileScope.FILESYSTEM, session_id, user, db)
    _require_agent_operations(context, "git.history")
    if not context.current_directory:
        raise ApiError(400, "file.workspaceNotSelected")
    arguments = {"path": _normalize_agent_path(context.current_directory), "ref": ref, "offset": offset}
    if commit is not None:
        arguments["commit"] = commit
    if file is not None:
        arguments["file"] = file
    await db.rollback()
    result = await _agent_request(context, "git.history", arguments, timeout=60)
    try:
        if file is not None:
            diff = GitFileDiffResponse.model_validate(result)
            _normalize_agent_path(diff.repository)
            if diff.file.path != file:
                raise ValueError("Agent returned a different Git file")
            return diff
        if commit is not None:
            return GitChangesResponse.model_validate(result)
        overview = GitHistoryResponse.model_validate(result)
        if overview.repository is not None:
            _normalize_agent_path(overview.repository)
        return overview
    except (ValidationError, ValueError, ApiError) as exc:
        raise ApiError(502, "executionAgent.protocolError") from exc


class GitReviewFile(GitChangedFile):
    revision: GitReviewRevision | None = None


class GitReviewResponse(GitChangesResponse):
    files: list[GitReviewFile] = Field(max_length=500)
    baseCommit: GitCommitId | None


class GitReviewDiffResponse(GitFileDiffResponse):
    file: GitReviewFile
    baseCommit: GitCommitId | None


class GitReviewMark(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    target_branch: str | None = Field(default=None, min_length=1, max_length=300)
    remote: str | None = Field(default=None, min_length=1, max_length=200)
    scope: GitReviewRevision
    file: str = Field(min_length=1, max_length=4096)
    revision: GitReviewRevision
    viewed: bool


def _review_scope(agent_id: UUID | None, directory: str | None, branch: str | None, remote: str | None) -> str:
    scope = [str(agent_id), directory, branch, remote if branch is not None else None]
    return hashlib.sha256(json.dumps(scope).encode()).hexdigest()


def _review_marks(review: dict, scope: str) -> dict[str, str]:
    return review.get("marks", {}) if review.get("scope") == scope else {}


def _review_file_key(file: str) -> str:
    return hashlib.sha256(file.encode()).hexdigest()


@router.get("/git-review")
async def get_git_review(
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    session_id: Annotated[UUID, Query()],
    target_branch: Annotated[str | None, Query(min_length=1, max_length=300)] = None,
    remote: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    file: Annotated[str | None, Query(min_length=1, max_length=4096)] = None,
):
    if file is not None:
        _validate_git_file(file)
    context = await _file_context(FileScope.FILESYSTEM, session_id, user, db)
    head = target_branch is None
    operation = "git.review.head" if head else "git.review"
    _require_agent_operations(context, operation)
    if not context.current_directory:
        raise ApiError(400, "file.workspaceNotSelected")
    scope = _review_scope(context.agent_id, context.current_directory, target_branch, remote)
    arguments = {"path": _normalize_agent_path(context.current_directory)}
    if target_branch is not None:
        arguments["targetBranch"] = target_branch
        if remote is not None:
            arguments["remote"] = remote
    if file is not None:
        arguments["file"] = file
        marks = {}
    else:
        state = await db.scalar(select(ChatSession.control_center).where(
            ChatSession.id == session_id, ChatSession.user_id == user.id,
        ))
        review = (state or {}).get("git_review") or {}
        marks = _review_marks(review.get("head", {}) if head else review, scope)
    await db.rollback()
    result = await _agent_request(context, operation, arguments, timeout=60)
    try:
        if file is not None:
            diff = GitReviewDiffResponse.model_validate(result)
            _normalize_agent_path(diff.repository)
            if diff.file.path != file:
                raise ValueError("Agent returned a different Git file")
            return diff
        if result == {"repository": None, "files": [], "truncated": False}:
            return {**result, "scope": scope, "baseCommit": None, "viewed": []}
        overview = GitReviewResponse.model_validate(result)
    except (ValidationError, ValueError, ApiError) as exc:
        raise ApiError(502, "executionAgent.protocolError") from exc
    return {
        **overview.model_dump(), "scope": scope,
        "viewed": [item.path for item in overview.files if item.revision is not None
                   and marks.get(_review_file_key(item.path)) == item.revision],
    }


@router.patch("/git-review", status_code=204)
async def set_git_review_mark(
    mark: GitReviewMark,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    session_id: Annotated[UUID, Query()],
):
    _validate_git_file(mark.file)
    session = await db.scalar(select(ChatSession).where(
        ChatSession.id == session_id, ChatSession.user_id == user.id, ~deleted_session_clause(),
    ).with_for_update())
    if session is None:
        raise ApiError(404, "session.notFound")
    if session.parent_session_id is not None:
        raise ApiError(403, "session.readOnly")
    scope = _review_scope(session.preferred_execution_agent_id, session.current_directory, mark.target_branch, mark.remote)
    if not session.current_directory or not session.preferred_execution_agent_id or mark.scope != scope:
        raise ApiError(409, "file.changed")
    state = session.control_center or {}
    review = state.get("git_review") or {}
    head = mark.target_branch is None
    marks = dict(_review_marks(review.get("head", {}) if head else review, scope))
    key = _review_file_key(mark.file)
    if mark.viewed:
        if key not in marks and len(marks) >= 1_000:
            del marks[next(iter(marks))]
        marks[key] = mark.revision
    elif marks.get(key) == mark.revision:
        del marks[key]
    else:
        return
    updated = {"scope": scope, "marks": marks}
    session.control_center = {**state, "git_review": {**review, **({"head": updated} if head else updated)}}
    await db.commit()


class RenameEntryRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4_096)
    name: str = Field(min_length=1, max_length=255)


class UpdateFileRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(strict=True, min_length=1, max_length=4_096)
    content: str = Field(strict=True)
    expected_revision: str = Field(strict=True, pattern=r"^[0-9a-f]{64}$")


class RevisionActivationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    path: str = Field(strict=True, min_length=1, max_length=1_200)
    file_id: UUID = Field(alias="fileId")
    expected_current_revision: int = Field(
        alias="expectedCurrentRevision", strict=True, ge=1
    )
    expected_current_sha256: str | None = Field(
        default=None,
        alias="expectedCurrentSha256",
        strict=True,
        pattern=r"^[0-9a-f]{64}$",
    )


class RevisionActivationResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    file_id: UUID = Field(alias="fileId")
    current_revision: int = Field(alias="currentRevision")
    current_sha256: str = Field(alias="currentSha256")


class WorkspaceUsageResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=True)

    scope: Literal["user"]
    used_bytes: int = Field(alias="usedBytes", ge=0)
    quota_bytes: int | None = Field(alias="quotaBytes", gt=0)


class OpenScadFileRenderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    path: str = Field(strict=True, min_length=1, max_length=1_200)
    expected_revision: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
        validation_alias=AliasChoices("expected_revision", "expectedRevision"),
    )
    output: Literal["preview", "stl"] = "preview"


class CopyMoveEntryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=4_096)
    destination: str = Field(min_length=1, max_length=4_096)
    destination_scope: FileScope
    destination_root_identity: str | None = Field(default=None, max_length=1_200)
    destination_session_id: UUID | None = None
    destination_execution_agent_id: UUID | None = None
    destination_current_directory: str | None = Field(default=None, max_length=4_096)


@router.post("/copy-jobs", status_code=status.HTTP_202_ACCEPTED)
async def start_copy_job(
    payload: copy_jobs.CopyRequest,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
) -> copy_jobs.CopyStatus:
    return await copy_jobs.start(payload, user, db)


@router.get("/copy-jobs")
async def list_copy_jobs(
    user: Annotated[UserAccount, Depends(require_user)],
    response: Response,
) -> dict[str, list[copy_jobs.CopyStatus]]:
    response.headers["Cache-Control"] = "private, no-store"
    return {"jobs": copy_jobs.statuses(user.id)}


@router.delete("/copy-jobs/{job_id}")
async def cancel_copy_job(
    job_id: UUID, user: Annotated[UserAccount, Depends(require_user)],
) -> copy_jobs.CopyStatus:
    return copy_jobs.cancel(user.id, job_id)


def _bearer_token(authorization: str | None) -> str:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token or " " in token:
        raise ApiError(401, "transfer.invalidTicket")
    return token


@router.get("/usage", response_model=WorkspaceUsageResponse)
async def get_workspace_usage(
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    session_id: Annotated[UUID, Query()],
) -> WorkspaceUsageResponse:
    context = await _file_context(FileScope.SESSION, session_id, user, db)
    assert context.root_files is not None
    try:
        used_bytes = await asyncio.to_thread(context.root_files.user_usage)
    except RootFileError as exc:
        raise _context_error(exc) from exc
    return WorkspaceUsageResponse(
        scope="user",
        used_bytes=used_bytes,
        quota_bytes=context.root_files.user_quota_bytes,
    )


async def _transfer_agent(db: AsyncSession, authorization: str | None) -> UUID:
    agent_id = await db.scalar(
        select(ExecutionAgent.id).where(
            ExecutionAgent.token_hash == hash_token(_bearer_token(authorization)),
            ExecutionAgent.revoked_at.is_(None),
            allowed_agents(await SettingsStore.load(db, GeneralSettings)),
        )
    )
    if agent_id is None:
        raise ApiError(401, "transfer.invalidTicket")
    return agent_id


@router.get("/transfers/{ticket_id}", name="workspace_transfer")
async def get_workspace_transfer(
    ticket_id: UUID,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    authorization: Annotated[str | None, Header()] = None,
    x_mato_transfer_token: Annotated[str | None, Header()] = None,
) -> StreamingResponse:
    agent_id = await _transfer_agent(db, authorization)
    try:
        if relays.contains(ticket_id):
            relay = relays.claim(ticket_id, x_mato_transfer_token or "", "download", owner_id=agent_id)
            await db.rollback()  # Release the authentication query's connection before streaming.
            return StreamingResponse(
                relay.stream(), media_type="application/octet-stream",
                headers={**_FILE_RESPONSE_HEADERS, "Content-Length": str(relay.size),
                         "Digest": relay.digest_header, "X-Accel-Buffering": "no"},
            )
        ticket = transfer_tickets.claim(
            ticket_id,
            x_mato_transfer_token or "",
            "download",
            owner_id=agent_id,
        )
    except TransferError as exc:
        raise ApiError(
            410 if exc.code == "transfer.expired" else 404, exc.code
        ) from exc
    assert ticket.expected_sha256 is not None
    return StreamingResponse(
        stream_ticket(ticket),
        media_type="application/octet-stream",
        headers={
            "Content-Length": str(ticket.expected_size),
            "Digest": (
                "sha-256="
                + base64.b64encode(bytes.fromhex(ticket.expected_sha256)).decode()
            ),
            **_FILE_RESPONSE_HEADERS,
        },
    )


@router.put("/transfers/{ticket_id}", name="workspace_transfer_upload")
async def put_workspace_transfer(
    ticket_id: UUID,
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db_session)],
    authorization: Annotated[str | None, Header()] = None,
    x_mato_transfer_token: Annotated[str | None, Header()] = None,
    content_length: Annotated[int | None, Header(ge=0)] = None,
    digest: Annotated[str | None, Header()] = None,
) -> Response:
    agent_id = await _transfer_agent(db, authorization)
    try:
        if relays.contains(ticket_id):
            relay = relays.claim(ticket_id, x_mato_transfer_token or "", "upload", owner_id=agent_id)
            await db.rollback()
            await relay.receive(request.stream(), content_length=content_length, digest_header=digest)
            return Response(status_code=status.HTTP_204_NO_CONTENT)
        ticket = transfer_tickets.claim(
            ticket_id,
            x_mato_transfer_token or "",
            "upload",
            owner_id=agent_id,
        )
        await transfer_tickets.receive(
            ticket,
            request.stream(),
            content_length=content_length,
            digest_header=digest,
        )
    except TransferError as exc:
        raise ApiError(
            410 if exc.code == "transfer.expired" else 400, exc.code
        ) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


class _WorkspaceClient(ExecutionClient):
    """Use the normal transfer client while enforcing HTTP workspace rights and error mapping."""

    def __init__(self, context: _FileContext):
        assert context.agent_id is not None
        super().__init__(context.agent_id, context.agent_operations, context.current_directory)
        self.context = context

    async def request(self, operation: str, arguments: dict, result_model: type[ExecutionResult],
                      *, timeout: float | None = None) -> ExecutionResult:
        options = {"timeout": timeout} if timeout is not None else {}
        result = await _agent_request(self.context, operation, arguments, **options)
        try:
            return result_model.model_validate(result, extra="forbid")
        except ValidationError as exc:
            raise ApiError(502, "executionAgent.protocolError") from exc


def _native_storage(context: _FileContext) -> ComputerStorage | SessionStorageAdapter:
    if context.agent_id is not None:
        return ComputerStorage(_WorkspaceClient(context))
    if context.root_files is None:
        raise ApiError(400, "file.invalidRoot")
    return SessionStorageAdapter(context.root_files)


def _storage(context: _FileContext) -> StorageAdapter:
    return context.tree if context.tree is not None else _native_storage(context)


async def _agent_revision(context: _FileContext, path: str) -> str:
    result = await _agent_request(
        context,
        "filesystem.read",
        {"path": _normalize_agent_path(path), "offset": 1, "limit": 1, "maxLineLength": 1},
    )
    revision = result.get("sha256")
    if not isinstance(revision, str) or not _SHA256_RE.fullmatch(revision):
        raise ApiError(502, "executionAgent.protocolError")
    return revision


@router.get("/entries")
async def list_entries(
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    path: str = ".",
    offset: Annotated[int, Query(ge=0)] = 0,
    scope: FileScope = FileScope.FILESYSTEM,
    session_id: UUID | None = None,
    current_directory: str | None = None,
    root_identity: Annotated[str | None, Query(max_length=1_200)] = None,
    execution_agent_id: UUID | None = None,
) -> dict:
    context = await _file_context(
        scope,
        session_id,
        user,
        db,
        current_directory=current_directory,
        root_identity=root_identity,
        execution_agent_id=execution_agent_id,
    )
    try:
        path = context.normalize_path(path)
        return {"path": path, **await _storage(context).list(path, offset)}
    except (RootFileError, ExecutionClientError) as exc:
        raise _context_error(exc) from exc


@router.post("/directories", status_code=status.HTTP_201_CREATED)
async def create_directory(
    payload: CreateDirectoryRequest,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: FileScope = FileScope.FILESYSTEM,
    session_id: UUID | None = None,
    current_directory: str | None = None,
    execution_agent_id: UUID | None = None,
    root_identity: Annotated[str | None, Query(max_length=1_200)] = None,
) -> dict:
    context = await _file_context(
        scope,
        session_id,
        user,
        db,
        root_identity=root_identity,
        current_directory=current_directory,
        execution_agent_id=execution_agent_id,
        for_update=session_id is not None,
    )
    try:
        name = validate_upload_filename(payload.name)
        path = context.normalize_path(_join_path(payload.parent, name))
        if context.root_files is None:
            await _prepare_mutation(db, user, context, path)
        await _storage(context).mkdir(path)
        return {"name": name, "path": path, "kind": "directory"}
    except (RootFileError, ExecutionClientError) as exc:
        raise _context_error(exc) from exc


@router.post("/files", status_code=status.HTTP_201_CREATED)
async def upload_file(
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    file: Annotated[UploadFile, File()],
    request: Request = None,
    parent: str = ".",
    scope: FileScope = FileScope.FILESYSTEM,
    session_id: UUID | None = None,
    current_directory: str | None = None,
    execution_agent_id: UUID | None = None,
    root_identity: Annotated[str | None, Query(max_length=1_200)] = None,
) -> dict:
    context = await _file_context(
        scope,
        session_id,
        user,
        db,
        root_identity=root_identity,
        current_directory=current_directory,
        execution_agent_id=execution_agent_id,
        for_update=session_id is not None,
    )
    max_upload_bytes = context.instance_limits.max_upload_bytes
    try:
        path = context.normalize_path(_join_path(parent, validate_upload_filename(file.filename)))
        if context.tree is not None:
            limit = min(max_upload_bytes, MAX_VFS_BYTES)
            data = await file.read(limit + 1)
            if len(data) > limit:
                raise ApiError(413, "file.tooLarge")
            await _prepare_mutation(db, user, context, path)
            await context.tree.write(path, data)
            entry = await context.tree.stat(path)
        else:
            storage = _native_storage(context)
            if context.agent_id is not None:
                await _prepare_mutation(db, user, context, path)
            entry = await storage.create_stream(path, file.file, max_upload_bytes)
            if context.agent_id is not None:
                entry = await storage.stat(path)
        return {"entry": entry}
    except (RootFileError, ExecutionClientError) as exc:
        raise _context_error(exc) from exc
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise ApiError(507, "file.storageFull") from exc
        raise
    finally:
        await file.close()


@router.get("/files/preview")
async def preview_file(
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    path: str,
    request: Request = None,
    scope: FileScope = FileScope.FILESYSTEM,
    session_id: UUID | None = None,
    current_directory: str | None = None,
    root_identity: Annotated[str | None, Query(max_length=1_200)] = None,
    execution_agent_id: UUID | None = None,
) -> dict:
    context = await _file_context(
        scope,
        session_id,
        user,
        db,
        current_directory=current_directory,
        root_identity=root_identity,
        execution_agent_id=execution_agent_id,
    )
    image_preview_bytes = context.instance_limits.max_image_preview_bytes
    text_preview_bytes = context.instance_limits.max_editable_text_bytes
    suffix = PurePosixPath(path).suffix.casefold()
    storage = _storage(context)
    try:
        path = context.normalize_path(path)
        if suffix in _AUDIO_MIME_TYPES or (suffix == ".pdf" and context.tree is None):
            entry = await storage.stat(path)
            if entry["kind"] != "file":
                raise ApiError(400, "file.notAFile")
            if suffix == ".pdf":
                return {"kind": "pdf", "mimeType": "application/pdf"}
            return {"kind": "audio", "mimeType": _AUDIO_MIME_TYPES[suffix]}
        if suffix == ".stl":
            data = await storage.read(path, _STL_PREVIEW_BYTES)
            try:
                await asyncio.to_thread(validate_binary_stl, data)
            except ValueError:
                return {"kind": "none", "reason": "unsupported"}
            return {"kind": "stl"}
        if context.agent_id is not None and suffix not in {*_IMAGE_SUFFIXES, ".svg"}:
            revision = await _agent_revision(context, path)
            data = await storage.read(path, text_preview_bytes)
            if hashlib.sha256(data).hexdigest() != revision:
                raise ApiError(409, "file.changed")
            try:
                content = data.decode("utf-8", errors="strict")
            except UnicodeDecodeError as exc:
                raise ApiError(400, "file.invalidEncoding") from exc
            if "\0" in content:
                return {"kind": "none", "reason": "unsupported"}
            return {
                "kind": (
                    "openscad"
                    if suffix == ".scad"
                    else "markdown" if suffix in _MARKDOWN_SUFFIXES else "text"
                ),
                "content": content,
                "encoding": "utf-8",
                "revision": revision,
            }
        limit = max(image_preview_bytes, text_preview_bytes)
        if suffix == ".svg":
            limit = min(image_preview_bytes, MAX_SAFE_SVG_BYTES)
        elif suffix == ".pdf":
            limit = MAX_VFS_BYTES
        elif suffix in _IMAGE_SUFFIXES:
            limit = image_preview_bytes
        data = await storage.read(path, limit)
    except (RootFileError, ExecutionClientError) as exc:
        raise _context_error(exc) from exc

    return await file_content.preview_bytes(data, suffix, image_preview_bytes, text_preview_bytes)


@router.put("/files")
async def update_file(
    payload: UpdateFileRequest,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    request: Request = None,
    scope: FileScope = FileScope.FILESYSTEM,
    session_id: UUID | None = None,
    current_directory: str | None = None,
    execution_agent_id: UUID | None = None,
    root_identity: Annotated[str | None, Query(max_length=1_200)] = None,
) -> dict:
    context = await _file_context(
        scope,
        session_id,
        user,
        db,
        root_identity=root_identity,
        current_directory=current_directory,
        execution_agent_id=execution_agent_id,
        for_update=session_id is not None,
    )
    data = payload.content.encode("utf-8")
    if len(data) > context.instance_limits.max_editable_text_bytes:
        raise ApiError(413, "file.tooLarge")
    try:
        path = context.normalize_path(payload.path)
        await _prepare_mutation(db, user, context, path)
        if context.root_files is not None:
            # Revoking grants released the session lock. Revalidate before replacement.
            context = await _file_context(
                scope, session_id, user, db, current_directory=current_directory,
                root_identity=root_identity, for_update=True,
            )
        storage = _storage(context)
        await storage.write(path, data, payload.expected_revision)
        result = {"revision": hashlib.sha256(data).hexdigest()}
        if context.agent_id is not None:
            result["entry"] = await storage.stat(path)
        elif context.root_files is not None:
            await db.commit()
        return result
    except (RootFileError, ExecutionClientError) as exc:
        raise _context_error(exc) from exc
    except OSError as exc:
        if exc.errno in {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}:
            raise ApiError(507, "file.storageFull") from exc
        if exc.errno == errno.EFBIG:
            raise ApiError(413, "file.tooLarge") from exc
        raise


@router.get("/files/revisions")
async def list_file_revisions(
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    path: str,
    session_id: UUID,
    root_identity: Annotated[str | None, Query(max_length=1_200)] = None,
) -> dict:
    context = await _file_context(
        FileScope.SESSION, session_id, user, db, root_identity=root_identity
    )
    assert context.root_files is not None
    try:
        revisions = await asyncio.to_thread(context.root_files.list_revisions, path)
    except RootFileError as exc:
        raise _context_error(exc) from exc
    return {
        "fileId": str(revisions[0].file_id) if revisions else None,
        "items": [
            {
                "revision": item.revision,
                "createdAt": item.created_at,
                "sizeBytes": item.size_bytes,
                "sha256": item.sha256,
                "current": item.current,
            }
            for item in revisions
        ],
    }


@router.get("/files/revisions/{revision}/preview")
async def preview_file_revision(
    revision: int,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    path: str,
    session_id: UUID,
    root_identity: Annotated[str | None, Query(max_length=1_200)] = None,
    file_id: UUID | None = None,
) -> dict:
    context = await _file_context(
        FileScope.SESSION, session_id, user, db, root_identity=root_identity
    )
    assert context.root_files is not None
    suffix = PurePosixPath(path).suffix.casefold()
    max_bytes = max(
        context.instance_limits.max_image_preview_bytes,
        context.instance_limits.max_editable_text_bytes,
    )
    if suffix == ".stl":
        max_bytes = _STL_PREVIEW_BYTES
    try:
        if file_id is not None:
            metadata = await asyncio.to_thread(context.root_files.file_revision, file_id, revision)
            suffix = PurePosixPath(metadata.path).suffix.casefold()
            if suffix == ".stl":
                max_bytes = _STL_PREVIEW_BYTES
        handle = await asyncio.to_thread(
            context.root_files.open_revision_by_id if file_id else context.root_files.open_revision,
            file_id or path, revision,
        )
        with handle:
            if suffix in _AUDIO_MIME_TYPES or suffix == ".pdf":
                return {"kind": "pdf" if suffix == ".pdf" else "audio", "mimeType": "application/pdf" if suffix == ".pdf" else _AUDIO_MIME_TYPES[suffix]}
            data = handle.read(max_bytes + 1)
    except RootFileError as exc:
        raise _context_error(exc) from exc
    if len(data) > max_bytes:
        return {"kind": "none", "reason": "tooLarge"}
    return await file_content.preview_bytes(
        data, suffix, context.instance_limits.max_image_preview_bytes,
        context.instance_limits.max_editable_text_bytes,
    )


@router.get("/files/revisions/{revision}/content")
async def content_file_revision(
    revision: int,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    path: str,
    session_id: UUID,
    root_identity: Annotated[str | None, Query(max_length=1_200)] = None,
    file_id: UUID | None = None,
) -> Response:
    context = await _file_context(
        FileScope.SESSION, session_id, user, db, root_identity=root_identity
    )
    assert context.root_files is not None
    try:
        metadata = await asyncio.to_thread(
            context.root_files.file_revision, file_id, revision
        ) if file_id else None
        suffix = PurePosixPath(metadata.path if metadata else path).suffix.casefold()
        max_bytes = (
            _STL_PREVIEW_BYTES if suffix == ".stl"
            else min(context.instance_limits.max_upload_bytes, MAX_FILE_ATTACHMENT_BYTES) if suffix in _AUDIO_MIME_TYPES or suffix == ".pdf"
            else context.instance_limits.max_image_preview_bytes
        )
        handle = await asyncio.to_thread(
            context.root_files.open_revision_by_id if file_id else context.root_files.open_revision,
            file_id or path, revision,
        )
        with handle:
            data = handle.read(max_bytes + 1)
    except RootFileError as exc:
        raise _context_error(exc) from exc
    if len(data) > max_bytes:
        raise ApiError(415, "file.previewUnavailable")
    preview = await file_content.preview_bytes(data, suffix, max_bytes, 0)
    if preview["kind"] not in {"image", "stl", "audio", "pdf"}:
        raise ApiError(415, "file.previewUnavailable")
    mime_type = preview["mimeType"]
    return Response(
        content=data, media_type=mime_type,
        headers=_SVG_RESPONSE_HEADERS if mime_type == "image/svg+xml" else _FILE_RESPONSE_HEADERS,
    )


@router.get("/files/revisions/{revision}/download")
async def download_file_revision(
    revision: int,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    path: str,
    session_id: UUID,
    root_identity: Annotated[str | None, Query(max_length=1_200)] = None,
    file_id: UUID | None = None,
) -> StreamingResponse:
    context = await _file_context(
        FileScope.SESSION, session_id, user, db, root_identity=root_identity
    )
    assert context.root_files is not None
    try:
        handle = await asyncio.to_thread(
            context.root_files.open_revision_by_id if file_id else context.root_files.open_revision,
            file_id or path, revision,
        )
    except RootFileError as exc:
        raise _context_error(exc) from exc
    filename = PurePosixPath(path).name or "download"
    return StreamingResponse(
        _stream_file(handle),
        media_type="application/octet-stream",
        headers={
            **_FILE_RESPONSE_HEADERS,
            "Content-Disposition": (
                'attachment; filename="download"; '
                f"filename*=UTF-8''{quote(filename, safe='')}"
            ),
        },
    )


@router.post(
    "/files/revisions/{revision}/activate", response_model=RevisionActivationResponse
)
async def activate_file_revision(
    revision: int,
    payload: RevisionActivationRequest,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    session_id: UUID,
    root_identity: Annotated[str | None, Query(max_length=1_200)] = None,
) -> RevisionActivationResponse:
    context = await _file_context(
        FileScope.SESSION, session_id, user, db, for_update=True, root_identity=root_identity
    )
    await _clear_context_grants(db, user, context, (payload.path,))
    await db.commit()
    context = await _file_context(
        FileScope.SESSION, session_id, user, db, for_update=True, root_identity=root_identity
    )
    assert context.root_files is not None
    try:
        result = await asyncio.to_thread(
            context.root_files.activate_revision,
            payload.path,
            revision,
            expected_file_id=payload.file_id,
            expected_current_revision=payload.expected_current_revision,
            expected_current_sha256=payload.expected_current_sha256,
        )
    except RootFileError as exc:
        raise _context_error(exc) from exc
    return RevisionActivationResponse(
        fileId=result.file_id,
        currentRevision=result.current_revision,
        currentSha256=result.sha256,
    )


@router.get("/files/content")
async def preview_image(
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    path: str,
    request: Request = None,
    scope: FileScope = FileScope.FILESYSTEM,
    session_id: UUID | None = None,
    current_directory: str | None = None,
    root_identity: Annotated[str | None, Query(max_length=1_200)] = None,
    execution_agent_id: UUID | None = None,
) -> Response:
    context = await _file_context(
        scope,
        session_id,
        user,
        db,
        current_directory=current_directory,
        root_identity=root_identity,
        execution_agent_id=execution_agent_id,
    )
    suffix = PurePosixPath(path).suffix.casefold()
    image_preview_bytes = context.instance_limits.max_image_preview_bytes
    max_bytes = _STL_PREVIEW_BYTES if suffix in {".stl", ".off"} else image_preview_bytes
    if suffix in _AUDIO_MIME_TYPES or suffix in _VIDEO_MIME_TYPES or suffix == ".pdf":
        max_bytes = min(context.instance_limits.max_upload_bytes, MAX_FILE_ATTACHMENT_BYTES)
    if suffix == ".svg":
        max_bytes = min(max_bytes, MAX_SAFE_SVG_BYTES)
    try:
        data = await _storage(context).read(context.normalize_path(path), max_bytes)
        if len(data) > max_bytes:
            raise ApiError(413, "file.tooLarge")
        if suffix in _AUDIO_MIME_TYPES:
            mime_type = _AUDIO_MIME_TYPES[suffix]
        elif suffix in _VIDEO_MIME_TYPES:
            mime_type = _VIDEO_MIME_TYPES[suffix]
        elif suffix == ".stl":
            await asyncio.to_thread(validate_binary_stl, data)
            mime_type = "model/stl"
        elif suffix == ".off":
            await asyncio.to_thread(validate_off, data)
            mime_type = "model/vnd.off"
        elif suffix == ".svg":
            await asyncio.to_thread(_validate_svg, data)
            mime_type = "image/svg+xml"
        elif suffix == ".pdf":
            if b"%PDF-" not in data[:1_024]:
                raise ApiError(415, "file.previewUnavailable")
            mime_type = "application/pdf"
        else:
            mime_type = image_mime_type(data)
            if mime_type is None or len(data) > image_preview_bytes:
                raise ApiError(415, "file.previewUnavailable")
            await asyncio.to_thread(
                validate_image, data, mime_type, max_bytes=image_preview_bytes
            )
    except (RootFileError, ExecutionClientError) as exc:
        raise _context_error(exc) from exc
    except (AttachmentError, ValueError) as exc:
        raise ApiError(415, "file.previewUnavailable") from exc
    headers = _SVG_RESPONSE_HEADERS if mime_type == "image/svg+xml" else _FILE_RESPONSE_HEADERS
    return Response(content=data, media_type=mime_type, headers=headers)


async def _openscad_config(db: AsyncSession, user: UserAccount, agent_id: UUID) -> OpenScadConfig:
    settings = await load_effective_integrations(db, user.id)
    instance = next(
        (
            item
            for item in settings.instances
            if item.enabled
            and item.integration_type == "openscad"
            and item.adapter_type == "openscad"
            and item.execution_agent_id == agent_id
        ),
        None,
    )
    if instance is None:
        raise ApiError(409, "openscad.notConfigured")
    try:
        return OpenScadConfig.model_validate(instance.config)
    except ValueError as exc:
        raise ApiError(409, "integration.invalidConfiguration") from exc


def _openscad_render_api_error(exc: ExecutionClientError) -> ApiError:
    if exc.code in {
        "file.changed",
        "file.workspaceNotSelected",
        "openscad.invalidExecutable",
    }:
        status_code = 409
    elif exc.code in {"file.directoryNotFound", "file.pathNotFound"}:
        status_code = 404
    elif exc.code == "file.accessDenied":
        status_code = 403
    elif exc.code in {
        "file.invalidPath",
        "file.notAFile",
        "file.symlinkForbidden",
        "file.unsupportedType",
    }:
        status_code = 400
    elif exc.code in {
        "file.operationTooLarge",
        "file.tooLarge",
        "openscad.projectTooLarge",
        "executionAgent.requestTooLarge",
    }:
        status_code = 413
    elif exc.code in {
        "openscad.invalidArchive",
        "openscad.previewFailed",
        "openscad.renderFailed",
        "openscad.unsafeProject",
        "tool.invalidArguments",
    }:
        status_code = 422
    elif exc.code == "executionAgent.timeout":
        status_code = 504
    elif exc.code == "file.unavailable":
        status_code = 500
    elif exc.code in {
        "executionAgent.protocolError",
        "executionAgent.responseTooLarge",
        "openscad.invalidArtifact",
    } or exc.code.startswith("cache."):
        status_code = 502
    else:
        status_code = 503
    return ApiError(status_code, exc.code)


@router.post("/files/openscad/render")
async def render_openscad_file(
    payload: OpenScadFileRenderRequest,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: FileScope = FileScope.FILESYSTEM,
    session_id: UUID | None = None,
    current_directory: str | None = None,
    root_identity: Annotated[str | None, Query(max_length=1_200)] = None,
    execution_agent_id: UUID | None = None,
) -> Response:
    if scope is FileScope.VFS or (scope is FileScope.FILESYSTEM and root_identity is not None):
        raise ApiError(400, "file.invalidRoot")
    session = await _write_session(db, session_id, user, lock=False) if session_id is not None else None
    if scope is FileScope.SESSION:
        if session is None:
            raise ApiError(400, "file.sessionRequired")
        await _session_root(db, user, session, root_identity, for_update=False)
        if session.preferred_execution_agent_id is None:
            raise ApiError(409, "openscad.notConfigured")
        execution_agent_id = session.preferred_execution_agent_id
        current_directory = session.current_directory
    agent_id = execution_agent_id or (session.preferred_execution_agent_id if session else None)
    directory = current_directory or (session.current_directory if session else None)
    if agent_id is None or not directory or not directory.startswith("/"):
        raise ApiError(400, "file.workspaceNotSelected")
    try:
        arguments = OpenScadRenderArguments(
            root="session" if scope is FileScope.SESSION else "workspace",
            path=payload.path,
            output=payload.output,
        )
    except ValueError as exc:
        raise ApiError(422, "validation.invalid", field="path") from exc
    config = await _openscad_config(db, user, agent_id)
    limits = await SettingsStore.load(db, InstanceLimits)
    context = await _agent_context(
        db, user, agent_id, instance_limits=limits, current_directory=directory, writable=False, lock_session=session,
    )
    _require_agent_operations(context, "integration.openscad.render", "cache.export")
    client = ExecutionClient(agent_id, context.agent_operations, directory)
    if scope is FileScope.SESSION:
        root = await _session_root(db, user, session, root_identity, for_update=True)
        context = _session_context(root, limits)
    if payload.expected_revision is not None:
        try:
            if context.agent_id is not None:
                revision = await _agent_revision(context, payload.path)
            else:
                source = await _storage(context).read(payload.path, MAX_TEXT_PREVIEW_BYTES)
                if len(source) > MAX_TEXT_PREVIEW_BYTES:
                    raise ApiError(413, "file.tooLarge")
                revision = hashlib.sha256(source).hexdigest()
        except RootFileError as exc:
            raise _context_error(exc) from exc
        if revision != payload.expected_revision:
            raise ApiError(409, "file.changed")
    root_files = context.root_files or RootFileService(session_id or UUID(int=0))
    try:
        rendered = await render_project(
            client,
            executable_path=config.binary_path,
            session_id=session_id or UUID(int=0),
            arguments=arguments,
            root_files=root_files,
        )
        data = await export_artifact(client, rendered.artifact)
        await asyncio.to_thread(
            validate_off if payload.output == "preview" else validate_binary_stl,
            data,
        )
    except ExecutionClientError as exc:
        raise _openscad_render_api_error(exc) from exc
    except RootFileError as exc:
        raise _context_error(exc) from exc
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        raise ApiError(502, "openscad.invalidArtifact") from exc
    return Response(
        content=data,
        media_type=rendered.artifact.content_type,
        headers={
            **_FILE_RESPONSE_HEADERS,
            "Content-Disposition": (
                f"{'attachment' if payload.output == 'stl' else 'inline'}; "
                f"filename*=UTF-8''{quote(rendered.artifact.filename, safe='')}"
            ),
        },
    )


@router.get("/files/provided/{session_id}/{message_id}/{index}/{action}")
async def provided_file(
    session_id: UUID,
    message_id: UUID,
    index: int,
    action: Literal["target", "download", "content"],
    request: Request,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
):
    message = await db.scalar(
        select(Message).join(ChatSession, Message.session_id == ChatSession.id).where(
            Message.id == message_id, Message.session_id == session_id,
            ChatSession.user_id == user.id, Message.role == "tool", ~deleted_session_clause(),
        )
    )
    references = public_file_actions(message) if message is not None else []
    if index < 0 or index >= len(references) or references[index]["operation"] != "provide":
        raise ApiError(404, "file.fileNotFound")
    reference = references[index]
    if reference["root"] == "vfs":
        if action != "download":
            raise ApiError(404, "file.fileNotFound")
        return await download_file(
            user, db, reference["path"], request, FileScope.VFS, root_identity=reference["rootIdentity"],
        )
    scope = FileScope.SESSION if reference["root"] == "session" else FileScope.FILESYSTEM
    context = await _file_context(
        scope, session_id, user, db,
        root_identity=reference.get("rootIdentity"),
        execution_agent_id=UUID(reference["executionAgentId"]) if reference.get("executionAgentId") else None,
        current_directory=reference.get("currentDirectory"),
    )
    path = reference["path"]
    if reference.get("fileId") and not reference.get("fileRevision"):
        raise ApiError(404, "file.fileNotFound")
    if reference.get("fileId") and reference.get("fileRevision"):
        try:
            revision = await asyncio.to_thread(
                context.root_files.file_revision, UUID(reference["fileId"]), reference["fileRevision"]
            )
            path = revision.path
        except RootFileError as exc:
            raise _context_error(exc) from exc
    if action in {"target", "content"}:
        if reference["kind"] != "file":
            raise ApiError(400, "file.notAFile")
        if action == "content":
            return await preview_image(
                user, db, path, request, scope, session_id,
                current_directory=reference.get("currentDirectory"),
                root_identity=reference.get("rootIdentity"),
                execution_agent_id=context.agent_id,
            )
        return {**reference, "path": path, "filename": PurePosixPath(path).name, "sessionId": str(session_id)}
    return await download_file(
        user, db, path, request, scope, session_id,
        current_directory=reference.get("currentDirectory"),
        root_identity=reference.get("rootIdentity"),
        execution_agent_id=context.agent_id,
        archive="zip" if reference["kind"] in {"directory", "collection"} else None,
        paths=reference.get("paths"),
        root_contents=reference.get("archiveRootContents", False),
    )


@router.get("/files/download")
async def download_file(
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    path: str,
    request: Request = None,
    scope: FileScope = FileScope.FILESYSTEM,
    session_id: UUID | None = None,
    current_directory: str | None = None,
    root_identity: Annotated[str | None, Query(max_length=1_200)] = None,
    execution_agent_id: UUID | None = None,
    archive: Literal["zip"] | None = None,
    paths: Annotated[list[str] | None, Query(min_length=1, max_length=1_000)] = None,
    root_contents: bool = False,
) -> Response:
    if paths is not None and archive != "zip":
        raise ApiError(400, "file.invalidPath")
    context = await _file_context(
        scope,
        session_id,
        user,
        db,
        current_directory=current_directory,
        root_identity=root_identity,
        execution_agent_id=execution_agent_id,
    )
    try:
        if context.tree is not None:
            if archive or root_contents:
                raise ApiError(400, "file.invalidRoot")
            return await file_content.personal_download(context.tree, context.normalize_path(path))
        storage = _native_storage(context)
        if archive == "zip":
            _require_agent_operations(context, "filesystem.stat", "filesystem.list", "filesystem.export")

            def archive_entry(item: dict) -> ArchiveEntry:
                return ArchiveEntry(item["path"], item["name"], item["kind"], item["size"])

            async def stat_source(source: str) -> ArchiveEntry:
                return archive_entry(await storage.stat(source))

            async def list_source(source: str, offset: int) -> ArchivePage:
                page = await storage.list(source, offset)
                return ArchivePage(
                    tuple(archive_entry(item) for item in page["entries"]),
                    page["hasMore"], page["nextOffset"],
                )

            archived = await create_zip_archive(
                [context.normalize_path(item) for item in (paths or [path])],
                stat_path=stat_source,
                list_directory=list_source,
                open_file=storage.open_stream,
                file_list=paths is not None,
                root_contents=root_contents,
            )
            handle, size, filename, media_type = (
                archived.content,
                archived.size,
                archived.filename,
                "application/zip",
            )
        else:
            handle = await storage.open_stream(context.normalize_path(path), MAX_TRANSFER_BYTES)
            size = None
            if context.agent_id is not None:
                size = handle.seek(0, SEEK_END)
                handle.seek(0)
            filename = PurePosixPath(path).name or "download"
            media_type = "application/octet-stream"
    except FileArchiveError as exc:
        status_code = 413 if exc.code == "file.operationTooLarge" else 400
        raise ApiError(status_code, exc.code, field=exc.field) from exc
    except (RootFileError, ExecutionClientError) as exc:
        raise _context_error(exc) from exc
    headers = {
        **_FILE_RESPONSE_HEADERS,
        "Content-Disposition": (
            "attachment; filename=\"download\"; "
            f"filename*=UTF-8''{quote(filename, safe='')}"
        ),
    }
    if size is not None:
        headers["Content-Length"] = str(size)
    return StreamingResponse(
        _stream_file(handle),
        media_type=media_type,
        headers=headers,
    )


@router.patch("/entries")
async def rename_entry(
    payload: RenameEntryRequest,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: FileScope = FileScope.FILESYSTEM,
    session_id: UUID | None = None,
    current_directory: str | None = None,
    execution_agent_id: UUID | None = None,
    root_identity: Annotated[str | None, Query(max_length=1_200)] = None,
) -> dict:
    context = await _file_context(
        scope,
        session_id,
        user,
        db,
        root_identity=root_identity,
        current_directory=current_directory,
        execution_agent_id=execution_agent_id,
        for_update=session_id is not None,
    )
    try:
        name = validate_upload_filename(payload.name)
        source = context.normalize_path(payload.path)
        parent = computer_parent(source) if context.agent_id is not None else str(PurePosixPath(source).parent)
        destination = context.normalize_path(_join_path(parent, name))
        await _prepare_mutation(db, user, context, source, destination)
        storage = _storage(context)
        if isinstance(storage, ComputerStorage):
            await storage.rename(source, destination)
        elif source != destination:
            await storage.move(source, destination)
        if context.tree is not None:
            await db.commit()
        entry = await storage.stat(destination)
        if context.root_files is not None and entry["kind"] == "directory":
            await rebase_directories(db, user.id, source, destination, session_id=context.root_files.session_id)
            await db.commit()
    except (RootFileError, ExecutionClientError) as exc:
        raise _context_error(exc) from exc
    except OSError as exc:
        if exc.errno in {errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP}:
            raise ApiError(501, "file.renameUnavailable") from exc
        raise
    return {"entry": entry}


@router.delete("/entries", status_code=status.HTTP_204_NO_CONTENT)
async def delete_entry(
    path: str,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    scope: FileScope = FileScope.FILESYSTEM,
    session_id: UUID | None = None,
    current_directory: str | None = None,
    execution_agent_id: UUID | None = None,
    root_identity: Annotated[str | None, Query(max_length=1_200)] = None,
) -> None:
    context = await _file_context(
        scope,
        session_id,
        user,
        db,
        root_identity=root_identity,
        current_directory=current_directory,
        execution_agent_id=execution_agent_id,
        for_update=session_id is not None,
    )
    try:
        path = context.normalize_path(path)
        await _prepare_mutation(db, user, context, path)
        await _storage(context).delete(path, recursive=True)
        if context.root_files is not None:
            await rebase_directories(db, user.id, path, None, session_id=context.root_files.session_id)
        if context.agent_id is None:
            await db.commit()
    except (RootFileError, ExecutionClientError) as exc:
        raise _context_error(exc) from exc


async def _transfer_vfs(
    context: _FileContext, user: UserAccount, payload: CopyMoveEntryRequest, move: bool,
    rename_on_conflict: bool,
) -> dict:
    tree = context.tree
    assert tree is not None
    src = await tree.resolve(context.normalize_path(payload.path))
    dst = await tree.resolve(context.normalize_path(payload.destination))
    if src.relative == "." or dst.relative == ".":
        raise ApiError(400, "file.rootMutationForbidden")
    if move and (src.kind != dst.kind or src.session_id != dst.session_id):
        raise ApiError(400, "file.crossBoundaryMoveUnavailable")

    # Only explicit transfers may address a session mount. Revoke grants in
    # the destination's native namespace (also the source's for a move).
    storage = tree.storage_for(dst)

    async def write(relative: str) -> str:
        candidate = dst if relative == dst.relative else await tree.resolve(dst.path.removesuffix(dst.relative) + relative)
        destination = context
        paths = (src.path, candidate.path) if move else (candidate.path,)
        if candidate.kind == "session":
            destination = _FileContext(root=FileRoot.SESSION, root_files=tree._session_files(candidate))
            paths = (src.relative, relative) if move else (relative,)
        await _clear_context_grants(tree.db, user, destination, paths)
        await tree.db.commit()
        await tree.recheck(src)
        await tree.recheck(candidate)
        await tree.transfer(src, candidate, move)
        return candidate.path

    relative, actual = await _write_destination(storage, dst.relative, write, rename=rename_on_conflict)
    if move:
        await tree.db.commit()
    entry = await storage.stat(relative)
    return {"entry": {**entry, "path": actual, "system": False}}


async def _copy_or_move_entry(
    payload: CopyMoveEntryRequest,
    user: UserAccount,
    db: AsyncSession,
    request: Request,
    *,
    move: bool,
    scope: FileScope,
    session_id: UUID | None,
    current_directory: str | None,
    execution_agent_id: UUID | None,
    root_identity: str | None = None,
    rename_on_conflict: bool = False,
) -> dict:
    scopes = {scope, payload.destination_scope}
    if scopes == {FileScope.SESSION, FileScope.VFS}:
        raise ApiError(400, "file.invalidRoot")
    if payload.destination_root_identity is not None and payload.destination_scope is not FileScope.VFS:
        raise ApiError(400, "file.invalidRoot")
    if scopes == {FileScope.FILESYSTEM, FileScope.VFS}:
        if move:
            raise ApiError(400, "file.crossBoundaryMoveUnavailable")
        if session_id is not None or payload.destination_session_id is not None:
            raise ApiError(400, "file.invalidRoot")
    source = await _file_context(
        scope,
        session_id,
        user,
        db,
        current_directory=current_directory,
        execution_agent_id=execution_agent_id,
        root_identity=root_identity,
        for_update=move and session_id is not None,
    )
    if source.tree is not None and payload.destination_scope is FileScope.VFS:
        if any(value is not None for value in (
            payload.destination_session_id, payload.destination_execution_agent_id,
            payload.destination_current_directory,
        )):
            raise ApiError(400, "file.invalidRoot")
        if payload.destination_root_identity not in (None, source.tree.binding):
            raise ApiError(409, "file.changed")
        try:
            return await _transfer_vfs(source, user, payload, move, rename_on_conflict)
        except RootFileError as exc:
            raise _context_error(exc) from exc
    destination_session_id = (
        payload.destination_session_id
        if payload.destination_execution_agent_id is not None
        else payload.destination_session_id or session_id
    )
    destination = await _file_context(
        payload.destination_scope,
        destination_session_id,
        user,
        db,
        current_directory=payload.destination_current_directory,
        root_identity=payload.destination_root_identity,
        execution_agent_id=payload.destination_execution_agent_id,
        for_update=destination_session_id is not None,
        # A move can only target the already resolved source computer.
        wake=not move,
    )
    tree = source.tree or destination.tree
    try:
        source_path = source.normalize_path(payload.path)
        destination_path = destination.normalize_path(payload.destination)
        if tree is not None:
            # Session mounts use the native session scope and its grant namespace.
            target = await tree.resolve(source_path if source.tree is not None else destination_path)
            tree._personal(target)
            if destination.agent_id is not None and destination_path.endswith("/"):
                raise ApiError(400, "file.rootMutationForbidden")
    except RootFileError as exc:
        raise _context_error(exc) from exc
    same_agent = source.agent_id is not None and source.agent_id == destination.agent_id
    same_managed_root = (
        source.root_files is not None
        and destination.root_files is not None
        and source.root is not None
        and destination.root is not None
        and source.root_files.root_identity(source.root)
        == destination.root_files.root_identity(destination.root)
    )
    if move and not (same_agent or same_managed_root):
        raise ApiError(400, "file.crossBoundaryMoveUnavailable")
    if destination.agent_id is not None and not destination.agent_writable:
        raise ApiError(403, "http.forbidden")
    if move and source.agent_id is not None and not source.agent_writable:
        raise ApiError(403, "http.forbidden")
    if same_agent:
        _require_agent_operations(
            source, "filesystem.move" if move else "filesystem.copy"
        )
        _require_agent_operations(destination, "filesystem.stat")
    else:
        _require_agent_operations(source, "filesystem.stat", "filesystem.export")
        _require_agent_operations(destination, "filesystem.import", "filesystem.stat")

    storage = _storage(destination)

    async def write(path: str) -> dict | None:
        if move:
            await _clear_context_grants(db, user, source, (source_path,))
        await _clear_context_grants(db, user, destination, (path,))
        await db.commit()
        if tree is not None:
            personal = await tree.resolve(path) if destination.tree else target
            tree._personal(personal)
            await tree.recheck(personal)
            await copy_file(
                _storage(source), source_path, storage, path,
                min(MAX_TRANSFER_BYTES, MAX_VFS_BYTES, tree.limits.max_upload_bytes),
                before_write=lambda: tree.recheck(personal),
            )
        elif move:
            await storage.move(source_path, path)
        elif same_agent or same_managed_root:
            await storage.copy(source_path, path)
        else:
            return await copy_file(_native_storage(source), source_path, storage, path, MAX_TRANSFER_BYTES)
        return None

    try:
        directory = (rename_on_conflict and (same_agent or same_managed_root)
                     and (await storage.stat(source_path))["kind"] == "directory")
        actual, entry = await _write_destination(
            storage, destination_path, write, rename=rename_on_conflict, directory=directory,
        )
        # A failed refresh after publication must never trigger another copy.
        if entry is None or destination.agent_id is not None:
            entry = await storage.stat(actual)
        if move and same_managed_root and entry["kind"] == "directory":
            await rebase_directories(db, user.id, source_path, actual, session_id=source.root_files.session_id)
            await db.commit()
        return {"entry": entry}
    except (RootFileError, ExecutionClientError) as exc:
        raise _context_error(exc) from exc


@router.post("/entries/copy")
async def copy_entry(
    payload: CopyMoveEntryRequest,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    request: Request,
    scope: FileScope = FileScope.FILESYSTEM,
    session_id: UUID | None = None,
    current_directory: str | None = None,
    execution_agent_id: UUID | None = None,
    root_identity: Annotated[str | None, Query(max_length=1_200)] = None,
    rename_on_conflict: bool = False,
) -> dict:
    return await _copy_or_move_entry(
        payload,
        user,
        db,
        request,
        move=False,
        rename_on_conflict=rename_on_conflict,
        scope=scope,
        root_identity=root_identity,
        session_id=session_id,
        current_directory=current_directory,
        execution_agent_id=execution_agent_id,
    )


@router.post("/entries/move")
async def move_entry(
    payload: CopyMoveEntryRequest,
    user: Annotated[UserAccount, Depends(require_user)],
    db: Annotated[AsyncSession, Depends(get_db_session)],
    request: Request,
    scope: FileScope = FileScope.FILESYSTEM,
    session_id: UUID | None = None,
    current_directory: str | None = None,
    execution_agent_id: UUID | None = None,
    root_identity: Annotated[str | None, Query(max_length=1_200)] = None,
) -> dict:
    return await _copy_or_move_entry(
        payload,
        user,
        db,
        request,
        move=True,
        scope=scope,
        root_identity=root_identity,
        session_id=session_id,
        current_directory=current_directory,
        execution_agent_id=execution_agent_id,
    )
