from __future__ import annotations

import asyncio
import hashlib
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from mato_loop_backend.integrations.arcane.client import (
    ArcaneClient,
    ArcaneConfig,
    ArcaneError,
    environment_id,
    segment,
)
from mato_loop_backend.integrations.arcane.project_config import (
    MAX_CONFIG_CHARACTERS,
    MAX_CONFIG_RESPONSE_BYTES,
    configuration,
    fingerprint,
    project_snapshot,
    read_snapshot,
)
from mato_loop_backend.integrations.contracts import (
    IntegrationAdapterDefinition,
    IntegrationContributions,
    IntegrationResource,
    ToolContribution,
    remote_error_params,
)
from mato_loop_backend.integrations.service import remember_resource_labels
from mato_loop_backend.models import Credential
from mato_loop_backend.permissions.policy import PermissionDecision
from mato_loop_backend.security import load_credential, read_credential
from mato_loop_backend.settings import IntegrationInstance
from mato_loop_backend.tools.actions import ToolAction
from mato_loop_backend.tools.argument_errors import invalid_argument
from mato_loop_backend.tools.arguments import ProtectedText, ResultDataRef
from mato_loop_backend.tools.contracts import ToolResult
from mato_loop_backend.tools.result_refs import recheck_transfers
from mato_loop_backend.tools.secrets import resolve_protected_text

ARCANE_CREDENTIAL_KIND = "arcane.api_key"

_ACCOUNTS = ToolAction("arcane.accounts.read", "Arcane-Instanzen auflisten", category="read")
_READ = ToolAction("arcane.read", "Docker-Ressourcen lesen", category="read")
_MANAGE = ToolAction("arcane.manage", "Docker-Ressourcen verwalten", category="write", mutates=True)
_DELETE = ToolAction("arcane.delete", "Docker-Ressourcen löschen", category="delete", mutates=True)

Kind = Literal["containers", "projects", "images", "volumes", "networks"]


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ArcaneAccounts(_Args):
    pass


class ArcaneInstance(_Args):
    integration_id: UUID


class ArcaneEnvironment(ArcaneInstance):
    environment_id: str = Field(
        pattern=r"^[A-Za-z0-9_-]{1,80}$",
        description="Use the id returned by arcane_environments, not the environment name.",
    )


class ArcaneList(ArcaneEnvironment):
    kind: Kind
    search: str | None = Field(default=None, max_length=160)
    start: int = Field(default=0, ge=0, le=100_000)
    limit: int = Field(default=20, ge=1, le=50)


class ArcaneGet(ArcaneEnvironment):
    kind: Kind
    resource_id: str = Field(min_length=1, max_length=256)
    view: Literal["summary", "updates"] = "summary"

    @model_validator(mode="after")
    def validate_view(self) -> ArcaneGet:
        if self.kind != "projects" and self.view != "summary":
            raise invalid_argument("Use view=updates only with kind=projects.", field="view")
        return self


class ArcaneLogs(ArcaneEnvironment):
    container_id: str = Field(min_length=1, max_length=256)
    tail: int = Field(default=200, ge=1, le=500)


ProjectId = Annotated[str, Field(min_length=1, max_length=256,
                                 description="Project id from arcane_list (kind=projects) or arcane_project_save, not the name.")]


class ArcaneProject(ArcaneEnvironment):
    project_id: ProjectId

    @property
    def path(self) -> str:
        return f"/agents/{self.environment_id}/projects/{segment(self.project_id)}"


class ArcaneProjectSave(ArcaneEnvironment):
    project_id: ProjectId | None = None
    snapshot_token: str | None = Field(default=None, min_length=1, max_length=4_096,
                                       description="Updates only: copy snapshotToken from arcane_project_config.")
    name: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9_-]{0,79}$")
    compose_content: Annotated[str, Field(min_length=1, max_length=MAX_CONFIG_CHARACTERS)] | ProtectedText | ResultDataRef | None = None
    env_content: Annotated[str, Field(max_length=MAX_CONFIG_CHARACTERS)] | ProtectedText | ResultDataRef | None = None
    override_content: Annotated[str, Field(max_length=MAX_CONFIG_CHARACTERS)] | ProtectedText | ResultDataRef | None = None

    @model_validator(mode="after")
    def validate_project(self) -> ArcaneProjectSave:
        if self.project_id is None:
            if not self.name or self.compose_content is None or self.snapshot_token is not None or self.override_content is not None:
                raise invalid_argument("For create, provide name and compose_content; omit snapshot_token and override_content.")
        elif self.snapshot_token is None or all(value is None for value in (self.name, self.compose_content, self.env_content, self.override_content)):
            raise invalid_argument("For update, provide snapshot_token and at least one changed configuration field.", reason="missing")
        return self


class ArcaneAction(ArcaneEnvironment):
    action: Literal[
        "start", "stop", "restart", "pause", "unpause", "redeploy",
        "down", "archive", "unarchive", "pull", "build", "update_services",
        "create_container", "create_volume", "create_network", "pull_image", "tag_image",
        "rename_volume", "connect_network", "disconnect_network", "auto_update",
    ]
    resource_id: str | None = Field(default=None, min_length=1, max_length=256)
    name: str | None = Field(default=None, min_length=1, max_length=256)
    tag: str | None = Field(default=None, min_length=1, max_length=128)
    image: str | None = Field(default=None, min_length=1, max_length=256)
    enabled: bool | None = None

    @model_validator(mode="after")
    def validate_action(self) -> ArcaneAction:
        needs_id = self.action not in {"create_container", "create_volume", "create_network", "pull_image"}
        if needs_id != (self.resource_id is not None):
            raise invalid_argument("Provide resource_id except for create_container, create_volume, create_network and pull_image.", field="resource_id")
        if (self.action in {"create_container", "create_volume", "create_network", "pull_image", "tag_image", "rename_volume", "connect_network", "disconnect_network"}) != (self.name is not None):
            raise invalid_argument("Provide name only for creation, pull_image, tag_image, rename_volume, connect_network and disconnect_network.", field="name")
        if (self.action == "tag_image") != (self.tag is not None):
            raise invalid_argument("Provide tag only for tag_image.", field="tag")
        if (self.action == "create_container") != (self.image is not None):
            raise invalid_argument("Provide image only for create_container.", field="image")
        if (self.action == "auto_update") != (self.enabled is not None):
            raise invalid_argument("Provide enabled only for auto_update.", field="enabled")
        return self


class ArcaneDelete(ArcaneGet):
    kind: Literal["containers", "projects", "images", "volumes", "networks"]


def _credential(record: Credential | None) -> str:
    if record is None or record.kind != ARCANE_CREDENTIAL_KIND:
        raise ArcaneError("integration.authenticationFailed")
    try:
        payload = read_credential(record)
    except Exception as exc:
        raise ArcaneError("integration.authenticationFailed") from exc
    if not isinstance(payload, dict) or set(payload) != {"api_key"} or not isinstance(payload["api_key"], str):
        raise ArcaneError("integration.authenticationFailed")
    return payload["api_key"]


def _binding(context: Any, integration_id: UUID) -> tuple[IntegrationInstance, str]:
    revision = context.bound_options.get("binding_revision")
    if context.bound_options.get("integration_id") != str(integration_id) or not isinstance(revision, str):
        raise ValueError("Arcane integration is not bound")
    instance = next((item for item in context.integration_settings.instances if item.id == integration_id
                     and item.enabled and item.adapter_type == "arcane" and item.integration_type == "infrastructure"), None)
    if instance is None or json.dumps(instance.binding_data(), ensure_ascii=True, separators=(",", ":"), sort_keys=True) != revision:
        raise ValueError("Arcane integration binding is stale")
    return instance, revision


@asynccontextmanager
async def _client(arguments: ArcaneInstance, context: Any):
    instance, _revision = _binding(context, arguments.integration_id)
    record = await load_credential(context.db, instance.credential_id, owner_id=instance.owner_id) if instance.credential_id else None
    config = ArcaneConfig.model_validate(instance.config)
    async with ArcaneClient(str(config.base_url), _credential(record)) as client:
        try:
            yield client
        except ArcaneError as exc:
            if not isinstance(arguments, ArcaneList | ArcaneGet | ArcaneProject) or (
                exc.code != "integration.unavailable" or exc.status_code != 503
            ):
                raise
            # Diagnose the authorized target only. A 503 alone does not establish that it is offline.
            target = arguments.environment_id
            params = {"environmentId": target, "statusCode": 503}
            code = "arcane.environmentRequestFailed"
            try:
                async with asyncio.timeout(5):
                    data, _ = await client.request("GET", f"/agents/{target}")
            except (ArcaneError, TimeoutError):
                data = None
            if isinstance(data, dict) and data.get("id") == target:
                if isinstance(name := data.get("name"), str) and name.strip():
                    params["environmentName"] = " ".join(name.split())[:80]
                if data.get("status") == "offline":
                    code = "arcane.environmentOffline"
            raise ArcaneError(code, status_code=503, params=params) from exc


async def _environments(client: ArcaneClient) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for start in range(0, 500, 50):
        page, _pagination = await client.request("GET", "/agents", params={"start": start, "limit": 50})
        if page is None:
            page = []
        if not isinstance(page, list) or len(page) > 50 or not all(isinstance(item, dict) for item in page):
            raise ArcaneError("integration.invalidResponse")
        result.extend(page)
        if len(page) < 50:
            return result
    raise ArcaneError("integration.responseTooLarge")


async def load_arcane_resources(instance: IntegrationInstance, credential: dict[str, Any] | None) -> tuple[IntegrationResource, ...]:
    if not isinstance(credential, dict) or set(credential) != {"api_key"}:
        raise ArcaneError("integration.authenticationFailed")
    config = ArcaneConfig.model_validate(instance.config)
    async with ArcaneClient(str(config.base_url), credential["api_key"]) as client:
        environments = await _environments(client)
    resources = []
    for item in environments:
        key = environment_id(item.get("id"))
        resources.append(IntegrationResource(key=key, label=str(item.get("name") or key)[:160]))
    return tuple(resources)


def _public(item: Any, kind: str) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise ArcaneError("integration.invalidResponse")
    fields = {
        "environments": ("id", "name", "status", "enabled", "isEdge", "connected"),
        "containers": ("id", "name", "image", "state", "status", "created", "ports", "activityId"),
        "projects": ("id", "name", "status", "statusReason", "isArchived", "createdAt", "updatedAt", "runningCount", "serviceCount", "runtimeServices", "activityId"),
        "images": ("id", "repoTags", "size", "created", "inUse", "activityId"),
        "volumes": ("id", "name", "driver", "scope", "size", "inUse", "containers", "activityId"),
        "networks": ("id", "name", "driver", "scope", "inUse", "isDefault", "containersList", "activityId"),
    }[kind]
    result = {}
    for key in fields:
        if key not in item:
            continue
        value = item[key]
        if isinstance(value, str):
            result[key] = value[:500]
        elif isinstance(value, bool | int | float) or value is None:
            result[key] = value
        elif isinstance(value, list):
            result[key] = [entry[:500] if isinstance(entry, str) else
                           {field: data[:500] if isinstance(data, str) else data
                            for field, data in entry.items() if field in {"id", "name", "image", "status", "health", "containerId", "containerName", "ipv4Address", "ipv6Address", "privatePort", "publicPort", "type"}}
                           for entry in value[:40] if isinstance(entry, str | dict)]
    return result


def _label_key(args: ArcaneInstance, revision: str, kind: str, resource_id: str) -> str:
    binding = hashlib.sha256(revision.encode()).hexdigest()
    environment = getattr(args, "environment_id", "") if kind != "environments" else ""
    return f"{binding}:{environment}:{kind}:{resource_id}"


async def _remember_resources(args: ArcaneInstance, context: Any, kind: str, items: list[dict[str, Any]]) -> None:
    named = []
    for item in items:
        name = item.get("name")
        if kind == "images":
            tags = item.get("repoTags")
            name = ", ".join(tag for tag in tags[:3] if isinstance(tag, str)) if isinstance(tags, list) else None
        resource_id = item.get("id")
        if isinstance(resource_id, str | int) and not isinstance(resource_id, bool) and isinstance(name, str) and name.strip():
            named.append((str(resource_id), " ".join(name.split())[:80]))
    if named:
        instance, revision = _binding(context, args.integration_id)
        await remember_resource_labels(context, instance, {
            _label_key(args, revision, kind, resource_id): name for resource_id, name in named
        })


def _resource_label(args: ArcaneInstance, context: Any, kind: str, resource_id: str) -> str:
    _instance, revision = _binding(context, args.integration_id)
    labels = getattr(getattr(context, "tool_settings", None), "resource_labels", {})
    name = labels.get(str(args.integration_id), {}).get(_label_key(args, revision, kind, resource_id))
    return f"{name} ({resource_id})" if name and name != resource_id else resource_id


def _target_display(args: ArcaneInstance, context: Any, target: str) -> str:
    if isinstance(args, ArcaneAction):
        kind = _ACTION_ROUTES[args.action][0] if args.action in _ACTION_ROUTES else {
            "auto_update": "containers", "rename_volume": "volumes", "tag_image": "images",
            "connect_network": "networks", "disconnect_network": "networks",
        }.get(args.action)
        resource_id = args.resource_id
    elif isinstance(args, ArcaneLogs):
        kind, resource_id = "containers", args.container_id
    elif isinstance(args, ArcaneProject | ArcaneProjectSave):
        kind, resource_id = "projects", args.project_id
    else:
        kind, resource_id = getattr(args, "kind", None), getattr(args, "resource_id", None)
    if kind and resource_id:
        target = target.replace(resource_id, _resource_label(args, context, kind, resource_id), 1)
    if isinstance(args, ArcaneAction) and args.action in {"connect_network", "disconnect_network"}:
        target = target.rsplit(" → ", 1)[0] + " → " + _resource_label(args, context, "containers", args.name)
    return target


def _result(value: Any) -> Any:
    from mato_loop_backend.tools.contracts import ToolResult

    return ToolResult.json({"data": value, "contentIsUntrusted": True})


def _error(code: str | ArcaneError) -> Any:
    if isinstance(code, ArcaneError):
        return ToolResult.error(code.code, params=code.params or remote_error_params(code.status_code))
    return ToolResult.error(code)


async def arcane_accounts(_args: ArcaneAccounts, context: Any) -> Any:
    ids = set(context.bound_options.get("integration_ids", ()))
    return _result([{"integrationId": str(item.id), "name": item.name[:160]} for item in context.integration_settings.instances
                    if str(item.id) in ids and item.enabled and item.adapter_type == "arcane"])


async def arcane_environments(args: ArcaneInstance, context: Any) -> Any:
    try:
        async with _client(args, context) as client:
            items = await _environments(client)
        safe = [_public(item, "environments") for item in items]
        await _remember_resources(args, context, "environments", safe)
        return _result(safe)
    except ValueError:
        return _error("integration.staleReference")
    except ArcaneError as exc:
        return _error(exc)


async def arcane_list(args: ArcaneList, context: Any) -> Any:
    try:
        async with _client(args, context) as client:
            data, pagination = await client.request("GET", f"/agents/{args.environment_id}/{args.kind}",
                                                    params={"start": args.start, "limit": args.limit, **({"search": args.search} if args.search else {})})
        if data is None:
            data = []
        if not isinstance(data, list) or len(data) > args.limit:
            raise ArcaneError("integration.invalidResponse")
        safe = [_public(item, args.kind) for item in data]
        await _remember_resources(args, context, args.kind, safe)
        result = _result({"items": safe, "pagination": pagination})
        if not safe and not args.start:
            result.metadata["noMatches"] = True
        return result
    except ValueError:
        return _error("integration.staleReference")
    except ArcaneError as exc:
        return _error(exc)


async def arcane_get(args: ArcaneGet, context: Any) -> Any:
    try:
        async with _client(args, context) as client:
            path = f"/agents/{args.environment_id}/{args.kind}/{segment(args.resource_id)}"
            data, _ = await client.request("GET", path + (f"/{args.view}" if args.view != "summary" else ""))
        safe = _public(data, args.kind)
        await _remember_resources(args, context, args.kind, [{**safe, "id": args.resource_id}])
        if args.view == "updates" and isinstance(data.get("updateInfo"), dict):
            info = data["updateInfo"]
            safe["updateInfo"] = {key: info[key] for key in ("status", "hasUpdate", "imageCount", "imagesWithUpdates", "imagesNotPulled", "errorCount")
                                  if key in info and isinstance(info[key], str | bool | int)}
        return _result(safe)
    except ValueError:
        return _error("integration.staleReference")
    except ArcaneError as exc:
        return _error(exc)


async def arcane_logs(args: ArcaneLogs, context: Any) -> Any:
    try:
        async with _client(args, context) as client:
            logs = await client.logs(args.environment_id, args.container_id, args.tail)
        return _result({"containerId": args.container_id, **logs})
    except ValueError:
        return _error("integration.staleReference")
    except ArcaneError as exc:
        return _error(exc)


def _project_snapshot_context(args: ArcaneEnvironment, context: Any, project_id: str) -> dict[str, str]:
    _instance, revision = _binding(context, args.integration_id)
    return {"integration_id": str(args.integration_id), "environment_id": args.environment_id,
            "project_id": project_id, "session_id": str(context.session.id), "binding_revision": revision}


async def arcane_project_config(args: ArcaneProject, context: Any) -> Any:
    try:
        binding = _project_snapshot_context(args, context, args.project_id)
        async with _client(args, context) as client:
            data, _ = await client.request("GET", args.path + "/compose", max_bytes=MAX_CONFIG_RESPONSE_BYTES)
        snapshot = configuration(data)
        await _remember_resources(args, context, "projects", [{"id": args.project_id, "name": snapshot.get("name")}])
        return _result(project_snapshot(snapshot, **binding))
    except ValueError:
        return _error("integration.staleReference")
    except ArcaneError as exc:
        return _error(exc)


async def arcane_project_save(args: ArcaneProjectSave, context: Any) -> Any:
    try:
        snapshot = read_snapshot(args.snapshot_token, **_project_snapshot_context(args, context, args.project_id)) if args.project_id else None
        body = {"name": args.name} if args.name is not None else {}
        for field, remote in (("compose_content", "composeContent"), ("env_content", "envContent"), ("override_content", "overrideContent")):
            value = getattr(args, field)
            if value is None:
                continue
            if isinstance(value, ResultDataRef):
                from mato_loop_backend.tools.result_data import resolve_result_data

                text = await resolve_result_data(context, value.data_ref, value.data_path)
                if isinstance(text, ToolResult):
                    return text
            else:
                resolved = await resolve_protected_text(context, value, integration_field=field)
                if isinstance(resolved, ToolResult):
                    return resolved
                text, _protected = resolved
            if len(text) > MAX_CONFIG_CHARACTERS or remote == "composeContent" and not text.strip():
                return ToolResult.error("tool.invalidArguments", field=field, params={"reason": "invalid_value", "hint": "Configuration text must not exceed 80000 characters; compose_content must not be blank."})
            if args.project_id and not text.strip() and not isinstance(value, str):
                return ToolResult.error("tool.invalidArguments", field=field, params={"reason": "invalid_value", "hint": "Do not clear configuration with protected text; omit the field or use an explicit plain empty string."})
            body[remote] = text
        context.integration_settings = await context.current_integrations()
        for request in _project_save_permission(args, context):
            if await context.ask_handler(request, check_only=True) != PermissionDecision.ALLOW:
                return _error("permission.denied")
        path = f"/agents/{args.environment_id}/projects"
        async with _client(args, context) as client:
            current_config = {}
            if args.project_id:
                path += f"/{segment(args.project_id)}"
                current, _ = await client.request("GET", path + "/compose", max_bytes=MAX_CONFIG_RESPONSE_BYTES)
                current_config = configuration(current)
                # ponytail: Arcane has no conditional config write; a remote edit between GET and PATCH can still race.
                if fingerprint(current_config) != snapshot["configurationDigest"]:
                    return _error("integration.changed")
            try:
                configuration({**current_config, **body})
            except ArcaneError:
                return ToolResult.error("tool.invalidArguments", params={"reason": "invalid_value", "hint": "Keep a non-empty compose_content, bounded configuration fields and a total configuration size of at most 256 KiB."})
            if blocked := await recheck_transfers(context):
                return blocked
            if args.project_id:
                data, _ = await client.request("PATCH", path, body=body, max_bytes=MAX_CONFIG_RESPONSE_BYTES)
            else:
                data, _ = await client.request("POST", path, multipart={"project": body, "manifest": {"fileChanges": []}})
        project = _public(data, "projects") if data is not None else {}
        await _remember_resources(args, context, "projects", [project])
        project_id = args.project_id or project.get("id")
        if isinstance(project_id, int) and not isinstance(project_id, bool):
            project_id = str(project_id)
        result = {"saved": True, "project": project, "deployed": False, "deploymentRequired": True}
        if isinstance(project_id, str) and project_id.strip() and len(project_id) <= 256:
            result["project_id"] = project_id
            result["nextStep"] = {
                "tool": "arcane_project_deploy", "description": "Only deploy if requested.",
                "arguments": {"integration_id": str(args.integration_id), "environment_id": args.environment_id, "project_id": project_id},
            }
        else:
            result["nextStep"] = {"tool": "arcane_list", "description": "Find the saved project id with kind=projects. Do not create it again."}
        return _result(result)
    except ValueError:
        return _error("integration.staleReference")
    except ArcaneError as exc:
        return _error(exc)


_ACTION_ROUTES = {
    # Resource kind, path suffix, action query value, NDJSON response.
    "start": ("containers", "", "start", False), "stop": ("containers", "", "stop", False),
    "restart": ("containers", "", "restart", False), "pause": ("containers", "", "pause", False),
    "unpause": ("containers", "", "unpause", False), "redeploy": ("containers", "/redeploy", None, False),
    "down": ("projects", "", "down", False),
    "archive": ("projects", "", "archive", False), "unarchive": ("projects", "", "unarchive", False),
    "pull": ("projects", "/deploy", "pull", True), "build": ("projects", "/build", None, True),
    "update_services": ("projects", "", "updateservices", False),
}


async def _project_runtime(client: ArcaneClient, path: str, project_id: str) -> dict[str, Any]:
    data, _ = await client.request("GET", path + "/runtime")
    runtime = _public(data, "projects")
    services = runtime.get("runtimeServices")
    health = "unknown"
    if isinstance(services, list) and services:
        checks = [item.get("health") if isinstance(item, dict) else None for item in services]
        if "unhealthy" in checks:
            health = "unhealthy"
        elif "starting" in checks:
            health = "starting"
        elif (
            len(services) == len(data["runtimeServices"]) == runtime.get("serviceCount", len(services))
            and runtime.get("runningCount", len(services)) == len(services)
            and all(check == "healthy" for check in checks)
            and all(item.get("status") == "running" for item in services)
        ):
            health = "healthy"
    return {"project_id": project_id, "health": health, "runtime": runtime}


async def _verify_project(client: ArcaneClient, path: str, project_id: str) -> dict[str, Any]:
    # A failed read must not turn a confirmed change into a retryable mutation failure.
    try:
        result = await _project_runtime(client, path, project_id)
    except ArcaneError as exc:
        result = {"project_id": project_id, "health": "unknown", "runtimeError": exc.code}
    if result["health"] == "starting" or "runtimeError" in result:
        result["nextStep"] = {"tool": "arcane_project_status", "description": "Check status only. Do not repeat the completed action."}
    return result


async def arcane_project_status(args: ArcaneProject, context: Any) -> ToolResult:
    try:
        async with _client(args, context) as client:
            return _result(await _project_runtime(client, args.path, args.project_id))
    except ValueError:
        return _error("integration.staleReference")
    except ArcaneError as exc:
        return _error(exc)


async def arcane_project_deploy(args: ArcaneProject, context: Any) -> ToolResult:
    try:
        async with _client(args, context) as client:
            path = args.path
            result = await client.request("POST", path + "/deploy", params={"action": "up"}, streamed=True)
            status = await _verify_project(client, path, args.project_id)
        return _result({**result, "deployed": True, **status})
    except ValueError:
        return _error("integration.staleReference")
    except ArcaneError as exc:
        if exc.code in {"integration.outcomeUnknown", "arcane.operationFailed", "arcane.composeFileUnreadable"}:
            return ToolResult.error(exc.code, params={
                **(exc.params or remote_error_params(exc.status_code) or {}),
                "hint": "Check arcane_project_status for this project_id before retrying. Do not assume rollback.",
            })
        return _error(exc)


async def arcane_action(args: ArcaneAction, context: Any) -> Any:
    try:
        env = f"/agents/{args.environment_id}"
        body = None
        params = None
        streamed = False
        if args.action in _ACTION_ROUTES:
            kind, suffix, action, streamed = _ACTION_ROUTES[args.action]
            path = f"{env}/{kind}/{segment(args.resource_id or '')}{suffix}"
            if action is not None:
                params = {"action": action}
        elif args.action == "create_container":
            # ponytail: basic containers only; add typed mounts and ports when a real workflow needs them.
            path, body = f"{env}/containers", {"name": args.name, "image": args.image}
        elif args.action == "create_volume":
            path, body = f"{env}/volumes", {"name": args.name}
        elif args.action == "create_network":
            path, body = f"{env}/networks", {"name": args.name, "options": {"driver": "bridge", "checkDuplicate": True}}
        elif args.action == "pull_image":
            path, body, streamed = f"{env}/images/pull", {"imageName": args.name}, True
        elif args.action == "rename_volume":
            path, body = f"{env}/volumes/{segment(args.resource_id or '')}/rename", {"name": args.name}
        elif args.action in {"connect_network", "disconnect_network"}:
            path, body = f"{env}/networks/{segment(args.resource_id or '')}", {"containerId": args.name}
            params = {"action": "connect" if args.action == "connect_network" else "disconnect"}
        elif args.action == "auto_update":
            path, body = f"{env}/containers/{segment(args.resource_id or '')}/autoupdate", {"enabled": args.enabled}
        else:
            path, body = f"{env}/images/{segment(args.resource_id or '')}/tag", {"repository": args.name, "tag": args.tag}
        async with _client(args, context) as client:
            response = await client.request("PUT" if args.action == "auto_update" else "POST", path, params=params, body=body, streamed=streamed)
            result = response if streamed else {"completed": True, "activityId": (response[0] or {}).get("activityId") if isinstance(response[0], dict) else None}
            if args.action == "update_services":
                result.update(await _verify_project(client, path, args.resource_id))
        return _result(result)
    except ValueError:
        return _error("integration.staleReference")
    except ArcaneError as exc:
        return _error(exc)


async def arcane_delete(args: ArcaneDelete, context: Any) -> Any:
    try:
        path = f"/agents/{args.environment_id}/{args.kind}/{segment(args.resource_id)}"
        async with _client(args, context) as client:
            await client.request("DELETE", path, body={"removeFiles": True, "removeVolumes": False} if args.kind == "projects" else None)
        return _result({"deleted": True})
    except ValueError:
        return _error("integration.staleReference")
    except ArcaneError as exc:
        return _error(exc)


def _accounts_permission(_args: ArcaneAccounts, _context: Any) -> tuple[Any, ...]:
    from mato_loop_backend.permissions.policy import PermissionRequest

    return (PermissionRequest(capability=_ACCOUNTS.capability, resource_type="network_service", resource_scope="arcane_accounts",
                              action_kind="arcane_accounts", risk_level="medium", title="Arcane-Instanzen auflisten?",
                              summary="Der Agent möchte die Arcane-Instanzen lesen.", resource_display="Arcane-Instanzen"),)


def _permission(args: ArcaneInstance, context: Any, capability: str, operation: str, target: str, *, sensitive_access: bool = False) -> tuple[Any, ...]:
    from mato_loop_backend.permissions.policy import (
        PermissionDisplayItem,
        integration_operation_permission,
    )

    instance, revision = _binding(context, args.integration_id)
    material = args.model_dump_json(exclude_unset=True)
    # Project tools share their arguments, not approval for reading sensitive configuration.
    if isinstance(args, ArcaneProject) and not sensitive_access:
        material = f"{capability}:runtime:{material}"
    target_key = hashlib.sha256(target.encode()).hexdigest()[:24]
    target_display = _target_display(args, context, target)
    environment = _resource_label(args, context, "environments", args.environment_id) if isinstance(args, ArcaneEnvironment) else "Instanz"
    label = {
        "start": "Container starten", "stop": "Container stoppen", "restart": "Container neu starten",
        "pause": "Container pausieren", "unpause": "Container fortsetzen", "redeploy": "Container erneut bereitstellen",
        "down": "Projekt stoppen", "archive": "Projekt archivieren",
        "unarchive": "Projekt wiederherstellen", "pull": "Projektabbilder laden", "build": "Projektabbilder bauen",
        "update_services": "Projektdienste aktualisieren", "create_container": "Container erstellen",
        "create_volume": "Volume erstellen", "create_network": "Netzwerk erstellen",
        "pull_image": "Abbild laden", "tag_image": "Abbild markieren", "rename_volume": "Volume umbenennen",
        "connect_network": "Container mit Netzwerk verbinden", "disconnect_network": "Container vom Netzwerk trennen",
        "auto_update": "Automatische Containerupdates ändern",
    }.get(operation, operation)
    return (replace(integration_operation_permission(
        capability=capability, integration_id=args.integration_id, binding_revision=revision,
        operation_key=f"arcane:{hashlib.sha256(material.encode()).hexdigest()}",
        resource_key=getattr(args, "environment_id", None),
        grant_resource_key=f"{getattr(args, 'environment_id', 'account')}:{target_key}",
        resource_display=f'Arcane "{instance.name[:100]}" · {environment}',
        title=f"Arcane: {label}?", summary=f"Der Agent möchte {label.lower()}: {target_display}.",
        display_items=(PermissionDisplayItem("Ziel", target_display),),
    ), sensitive_access=sensitive_access),)


def _environments_permission(args: ArcaneInstance, context: Any) -> tuple[Any, ...]:
    return _permission(args, context, _READ.capability, "Umgebungen lesen", "Umgebungen")


def _read_permission(args: ArcaneList | ArcaneGet, context: Any) -> tuple[Any, ...]:
    return _permission(args, context, _READ.capability, "Ressourcen lesen", f"{args.kind}: {getattr(args, 'resource_id', 'Liste')}")


def _logs_permission(args: ArcaneLogs, context: Any) -> tuple[Any, ...]:
    return _permission(args, context, _READ.capability, "Protokoll lesen", f"Container: {args.container_id}")


def _manage_permission(args: ArcaneAction, context: Any) -> tuple[Any, ...]:
    target = f"{args.resource_id or args.name}"
    if args.resource_id and args.name:
        target += f" → {args.name}"
    if args.image:
        target += f" · {args.image}"
    if args.tag:
        target += f":{args.tag}"
    if args.enabled is not None:
        target += f" · {'einschalten' if args.enabled else 'ausschalten'}"
    requests = _permission(args, context, _MANAGE.capability, args.action, target)
    if args.action == "update_services":
        requests += _permission(args, context, _READ.capability, "Projektzustand prüfen", target)
    return requests


def _project_status_permission(args: ArcaneProject, context: Any) -> tuple[Any, ...]:
    return _permission(args, context, _READ.capability, "Projektzustand prüfen", f"projects: {args.project_id}")


def _project_deploy_permission(args: ArcaneProject, context: Any) -> tuple[Any, ...]:
    return _permission(args, context, _MANAGE.capability, "Projekt bereitstellen", args.project_id) + _project_status_permission(args, context)


def _project_config_permission(args: ArcaneProject, context: Any) -> tuple[Any, ...]:
    return _permission(args, context, _READ.capability, "Projektkonfiguration lesen", args.project_id, sensitive_access=True)


def _project_save_permission(args: ArcaneProjectSave, context: Any) -> tuple[Any, ...]:
    from mato_loop_backend.permissions.policy import PermissionDisplayItem

    if args.project_id:
        read_snapshot(args.snapshot_token, **_project_snapshot_context(args, context, args.project_id))
    request = _permission(args, context, _MANAGE.capability, "Projektkonfiguration speichern", args.project_id or args.name)[0]
    previews = []
    for field, label in (("compose_content", "Compose"), ("env_content", "Umgebung"), ("override_content", "Compose-Override")):
        value = getattr(args, field)
        if value is not None:
            text = value if isinstance(value, str) else json.dumps(value.model_dump(mode="json"), ensure_ascii=False)
            previews.append(PermissionDisplayItem(label, text, "code"))
    if args.name is not None:
        previews.append(PermissionDisplayItem("Projektname", args.name))
    requests = (replace(request, display_items=(*request.display_items, *previews)),)
    if args.project_id:
        requests += _permission(args, context, _READ.capability, "Projektkonfiguration prüfen", args.project_id, sensitive_access=True)
        if any(isinstance(value, str) and not value.strip() for value in (args.env_content, args.override_content)):
            requests += _permission(args, context, _DELETE.capability, "Projektkonfiguration leeren", args.project_id)
    return requests


def _delete_permission(args: ArcaneDelete, context: Any) -> tuple[Any, ...]:
    return _permission(args, context, _DELETE.capability, "Löschen", f"{args.kind}: {args.resource_id}")


ARCANE_ADAPTER = IntegrationAdapterDefinition(
    integration_type="infrastructure", adapter_type="arcane", config_model=ArcaneConfig,
    contribution_factory=lambda _instance: IntegrationContributions(),
    resource_loader=load_arcane_resources,
    resource_actions=(_READ, _MANAGE, _DELETE),
    shared_tools=(
        ToolContribution(name="arcane_accounts", description="List configured Arcane instances.", arguments_model=ArcaneAccounts,
                         handler=arcane_accounts, label="Arcane-Instanzen auflisten", icon="dns", actions=(_ACCOUNTS,),
                         authorization_factory=_accounts_permission, releases_private_data=True),
        ToolContribution(name="arcane_environments", description="List accessible Docker environments in one Arcane instance.",
                         arguments_model=ArcaneInstance, handler=arcane_environments, label="Arcane-Umgebungen auflisten", icon="dns",
                         actions=(_READ,), instance_argument="integration_id", authorization_factory=_environments_permission, releases_private_data=True),
        ToolContribution(name="arcane_list", description="List containers, projects, images, volumes, or networks in one environment.",
                         arguments_model=ArcaneList, handler=arcane_list, label="Docker-Ressourcen auflisten", icon="list",
                         actions=(_READ,), instance_argument="integration_id", resource_argument="environment_id",
                         authorization_factory=_read_permission, releases_private_data=True),
        ToolContribution(name="arcane_get", description="Read a Docker resource summary or check a project's image updates. For service health use arcane_project_status.",
                         arguments_model=ArcaneGet, handler=arcane_get, label="Docker-Ressource lesen", icon="info",
                         actions=(_READ,), instance_argument="integration_id", resource_argument="environment_id",
                          authorization_factory=_read_permission, releases_private_data=True),
        ToolContribution(name="arcane_project_config", description="Read Compose, environment and override content plus included Compose files. Requires sensitive read access. Pass snapshotToken to arcane_project_save for updates.",
                         arguments_model=ArcaneProject, handler=arcane_project_config, label="Compose-Projektkonfiguration lesen", icon="description",
                         actions=(_READ,), instance_argument="integration_id", resource_argument="environment_id",
                         authorization_factory=_project_config_permission, releases_private_data=True),
        ToolContribution(name="arcane_project_save", description="Create or update a Docker Compose project without deploying it. Create: name and compose_content. Update: project_id and snapshot_token from arcane_project_config; omitted fields stay unchanged. Use protected text value_ref from secret_input or variable_read for new secrets. Empty env_content/override_content clears the file and requires delete access on updates. Protected text cannot clear files. Included files are read-only. Deploy separately with arcane_project_deploy.",
                         arguments_model=ArcaneProjectSave, handler=arcane_project_save, label="Compose-Projektkonfiguration speichern", icon="save",
                         actions=(_MANAGE, _READ, _DELETE), alternative_action_groups=(frozenset({_MANAGE.capability, _READ.capability, _DELETE.capability}),),
                         instance_argument="integration_id", resource_argument="environment_id",
                         authorization_factory=_project_save_permission, releases_private_data=True),
        ToolContribution(name="arcane_project_deploy", description="Deploy or redeploy a saved Docker Compose project in Arcane. Use the project_id from save or list. A completed deployment does not guarantee healthy services. If health is starting or runtimeError is present, check arcane_project_status instead of deploying again.",
                         arguments_model=ArcaneProject, handler=arcane_project_deploy, label="Compose-Projekt bereitstellen", icon="rocket_launch",
                         actions=(_MANAGE, _READ), instance_argument="integration_id", resource_argument="environment_id",
                         authorization_factory=_project_deploy_permission, releases_private_data=True),
        ToolContribution(name="arcane_project_status", description="Check a Docker Compose project's running services and health without changing it. Unknown health is not proof of failure. Use containerId from runtimeServices with arcane_logs for diagnosis.",
                         arguments_model=ArcaneProject, handler=arcane_project_status, label="Compose-Projektstatus prüfen", icon="monitor_heart",
                         actions=(_READ,), instance_argument="integration_id", resource_argument="environment_id",
                         authorization_factory=_project_status_permission, releases_private_data=True),
        ToolContribution(name="arcane_logs", description="Read a snapshot of the last tail container log lines, bounded to 32 KiB. A finished Arcane stream has no end marker; captureComplete=false means capture stopped after an idle or time bound, not proof of complete logs.",
                         arguments_model=ArcaneLogs, handler=arcane_logs, label="Containerprotokoll lesen", icon="article",
                         actions=(_READ,), instance_argument="integration_id", resource_argument="environment_id",
                         authorization_factory=_logs_permission, releases_private_data=True),
        ToolContribution(name="arcane_action", description="For Docker Compose projects, use down to stop or update_services to update services, with resource_id set to the project ID. Use arcane_project_deploy to deploy. Only containers support start, stop, restart and redeploy. Project update_services checks runtime; use arcane_project_status if verification fails. Never repeat a confirmed change just to check status.",
                         arguments_model=ArcaneAction, handler=arcane_action, label="Docker-Ressource verwalten", icon="settings",
                         actions=(_MANAGE, _READ), alternative_action_groups=(frozenset({_MANAGE.capability, _READ.capability}),), instance_argument="integration_id", resource_argument="environment_id",
                         authorization_factory=_manage_permission, releases_private_data=True),
        ToolContribution(name="arcane_delete", description="Delete a container, project, image, volume, or network.",
                         arguments_model=ArcaneDelete, handler=arcane_delete, label="Docker-Ressource löschen", icon="delete",
                         actions=(_DELETE,), instance_argument="integration_id", resource_argument="environment_id",
                         authorization_factory=_delete_permission, releases_private_data=True),
    ),
)
