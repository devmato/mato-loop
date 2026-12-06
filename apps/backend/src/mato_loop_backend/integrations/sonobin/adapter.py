from __future__ import annotations

from dataclasses import replace
from functools import partial
from tempfile import SpooledTemporaryFile
from typing import Any

import anyio
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

from mato_loop_backend.integrations.contracts import (
    IntegrationAdapterDefinition,
    IntegrationContributions,
    IntegrationResource,
    ToolContribution,
)
from mato_loop_backend.integrations.execution import selected_integration_binding
from mato_loop_backend.integrations.mcp.adapter import (
    McpConfig,
    mcp_contributions,
    mcp_model_tool_name,
    mcp_resources,
)
from mato_loop_backend.integrations.mcp.client import McpClient, McpClientError
from mato_loop_backend.integrations.mcp.oauth import connection_token
from mato_loop_backend.integrations.sonobin.client import download_asset, download_ticket
from mato_loop_backend.permissions.policy import PermissionDecision, PermissionDisplayItem
from mato_loop_backend.tools.actions import _FILE_PROVIDE, _SESSION_FILES_WRITE, ToolAction
from mato_loop_backend.tools.contracts import ToolFileAction, ToolResult

# shortcut: remote operations share one write category; split them before per-tool category defaults.
SONOBIN_ACTION = ToolAction(
    "sonobin.call", "SonoBin-Funktion ausführen", category="write"
)

SONOBIN_TOOL_LABELS = {
    "list_recordings": "Aufnahmen auflisten",
    "list_recordings_without_tracks": "Aufnahmen ohne Bibliothekstitel auflisten",
    "get_recording": "Aufnahme anzeigen",
    "get_metadata_candidate": "Metadaten-Kandidaten anzeigen",
    "list_tracks": "Bibliothekstitel auflisten",
    "get_track": "Bibliothekstitel anzeigen",
    "get_mcp_context": "Konto und Rechte anzeigen",
    "list_providers": "Musik-Provider auflisten",
    "search_music": "Musik durchsuchen",
    "list_playlists": "Playlists auflisten",
    "get_playlist": "Playlist anzeigen",
    "list_playlist_tracks": "Playlist-Einträge auflisten",
    "create_playlist": "Playlist erstellen",
    "update_playlist": "Playlist bearbeiten",
    "delete_playlist": "Playlist löschen",
    "add_playlist_tracks": "Playlist-Titel hinzufügen",
    "remove_playlist_tracks": "Playlist-Einträge entfernen",
    "reorder_playlist_tracks": "Playlist-Einträge umsortieren",
    "list_likes": "Favoriten auflisten",
    "set_track_like": "Titel-Favorit setzen oder entfernen",
    "import_remote_track": "Remote-Titel importieren",
    "get_acquisition_status": "Titel-Importstatus anzeigen",
    "get_asset": "Audio-Asset anzeigen",
    "create_manual_candidate": "Manuellen Metadaten-Kandidaten erstellen",
    "update_manual_candidate": "Metadaten-Kandidaten bearbeiten",
    "delete_candidate": "Metadaten-Kandidaten löschen",
    "search_musicbrainz": "MusicBrainz durchsuchen",
    "add_musicbrainz_candidate": "MusicBrainz-Kandidaten hinzufügen",
    "identify_asset": "Audio-Asset erkennen",
    "create_track": "Bibliothekstitel erstellen",
    "set_track_candidate": "Metadaten-Kandidaten zuweisen",
    "delete_track": "Bibliothekstitel löschen",
    "set_preferred_asset": "Bevorzugtes Audio-Asset festlegen",
    "set_asset_source_candidate": "Quellenkandidaten für Audio-Asset festlegen",
    "move_asset": "Audio-Asset verschieben",
    "acquire_recording_asset": "Audio-Asset herunterladen",
    "get_asset_download_url": "SonoBin-Audiodatei herunterladen",
    "merge_recordings": "Aufnahmen zusammenführen",
    "delete_asset": "Audio-Asset löschen",
    "delete_recording": "Aufnahme löschen",
    "list_jobs": "Hintergrundaufträge auflisten",
    "get_job": "Hintergrundauftrag anzeigen",
    "cancel_job": "Hintergrundauftrag abbrechen",
    "get_diagnostics_overview": "Diagnoseübersicht anzeigen",
    "list_diagnostic_entries": "Diagnoseeinträge auflisten",
    "get_diagnostic_entry": "Diagnoseeintrag anzeigen",
    "get_runtime_diagnostics": "Laufzeitdiagnose anzeigen",
    "get_integration_diagnostics": "Integrationsdiagnose anzeigen",
    "get_player_diagnostics": "Player-Diagnose anzeigen",
    "get_playback_diagnostic_events": "Wiedergabe-Diagnoseereignisse anzeigen",
    "list_generator_runs": "Generator-Ausführungen auflisten",
    "get_generator_run": "Generator-Ausführung anzeigen",
}


def sonobin_base_url(value: str | HttpUrl) -> str:
    url = HttpUrl(str(value))
    if (url.scheme != "https" or url.username is not None or url.password is not None
        or url.query is not None or url.fragment is not None):
        raise ValueError("SonoBin requires an HTTPS base URL without credentials, query, or fragment")
    return str(url).rstrip("/").removesuffix("/mcp")


class SonoBinConfig(McpConfig):
    @field_validator("endpoint", mode="before")
    @classmethod
    def normalize_endpoint(cls, value: Any) -> str:
        return sonobin_base_url(value) + "/mcp/"


class DownloadArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    asset_id: int = Field(strict=True, gt=0, le=2**63 - 1)
    path: str = Field(min_length=1, max_length=4096, description="New relative session-file path with the original audio extension.")


def _download_tool(tool: ToolContribution, instance, output_schema) -> ToolContribution:
    from mato_loop_backend.files import access as files_access

    def authorize(args, context):
        path = context.root_files.normalize_relative_path(args.path)
        request, = tool.authorization_factory({"asset_id": args.asset_id}, context)
        return (
            replace(request, display_items=(PermissionDisplayItem("Audio-Asset", str(args.asset_id)),)),
            files_access.filesystem_permission(
                context, root="session", path=path, capability="session.files.write",
                action_kind="download_file", action_label="SonoBin-Audiodatei speichern",
            ),
            files_access.filesystem_permission(
                context, root="session", path=path, capability="file.provide",
                action_kind="provide_file", action_label="SonoBin-Audiodatei bereitstellen",
            ),
        )

    async def download(args: DownloadArguments, context) -> ToolResult:
        if files_access.delegated_session_files(context, "session"):
            return ToolResult.error("tool.unavailable")
        path = context.root_files.normalize_relative_path(args.path)
        try:
            current, _ = selected_integration_binding(
                context, instance.id, integration_type="music", adapter_type="sonobin",
            )
        except ValueError:
            return ToolResult.error("tool.unavailable")
        for request in authorize(args, context):
            if await context.ask_handler(request, check_only=True) != PermissionDecision.ALLOW:
                return ToolResult.error("permission.denied")
        if await files_access.active_file_is_dirty(context, "session", path):
            return ToolResult.error("file.activeDirty", field="path")

        endpoint = str(SonoBinConfig.model_validate(current.config).endpoint)
        limit = context.root_files.MAX_OPERATION_BYTES
        try:
            token = await connection_token(context.db, current, user_id=context.session.user_id)
            payload, failed = await McpClient(endpoint, token).call_tool(
                "get_asset_download_url", {"asset_id": args.asset_id}, output_schema,
            )
            if failed:
                return ToolResult.error("integration.requestFailed", params={"hint": (
                    "Check the SonoBin asset ID, account administrator rights and SONOBIN_MCP_PUBLIC_BASE_URL."
                )})
            ticket = download_ticket(payload, args.asset_id)
            with SpooledTemporaryFile(max_size=1024 * 1024, mode="w+b") as content:
                await download_asset(sonobin_base_url(endpoint), args.asset_id, ticket, content, limit)
                context.integration_settings = await context.current_integrations()
                try:
                    selected_integration_binding(
                        context, instance.id, integration_type="music", adapter_type="sonobin",
                    )
                except ValueError:
                    return ToolResult.error("tool.unavailable")
                for request in authorize(args, context):
                    if await context.ask_handler(request, check_only=True) != PermissionDecision.ALLOW:
                        return ToolResult.error("permission.denied")
                if await files_access.active_file_is_dirty(context, "session", path):
                    return ToolResult.error("file.activeDirty", field="path")
                content.seek(0)
                created = await anyio.to_thread.run_sync(
                    partial(context.root_files.create_file, "session", path, content, max_bytes=limit),
                )
        except McpClientError as exc:
            return ToolResult.error(exc.code)

        revision = await anyio.to_thread.run_sync(context.root_files.working_revision, created.path)
        action = ToolFileAction(
            operation="provide", root="session", root_identity=context.root_files.root_identity("session"),
            path=created.path, filename=created.name, size_bytes=created.size,
            file_id=str(revision.file_id), file_revision=revision.revision,
        )
        return ToolResult.json(
            {"root": "session", "path": created.path, "sizeBytes": created.size, "provided": True},
            file_actions=(action,),
        )

    return replace(
        tool, label=SONOBIN_TOOL_LABELS["get_asset_download_url"], icon="download",
        description=(tool.description.split("\n", 1)[0] + "\n"
                     "Download an original audio asset to a new session file and provide it in chat. "
                     "Use an asset ID, not a track ID. Requires SonoBin administrator rights."),
        arguments_model=DownloadArguments, arguments_schema=None, handler=download,
        actions=(SONOBIN_ACTION, _SESSION_FILES_WRITE, _FILE_PROVIDE), authorization_factory=authorize,
    )


def _contributions(instance) -> IntegrationContributions:
    contributions = mcp_contributions(
        instance,
        action=SONOBIN_ACTION,
        labels=SONOBIN_TOOL_LABELS,
        icon="library_music",
        approval_title="SonoBin-Funktion ausführen?",
        approval_summary="Der Agent möchte auf die verbundene SonoBin-Bibliothek zugreifen.",
    )
    item = next((item for item in SonoBinConfig.model_validate(instance.config).tools
                 if item.name == "get_asset_download_url"), None)
    if item is None:
        return contributions
    name = mcp_model_tool_name(instance.id, item.name, instance.name)
    return replace(contributions, tools=tuple(
        _download_tool(tool, instance, item.output_schema) if tool.name == name else tool
        for tool in contributions.tools
    ))


async def _resources(
    instance, credential: dict[str, Any] | None
) -> tuple[IntegrationResource, ...]:
    return await mcp_resources(instance, credential, labels=SONOBIN_TOOL_LABELS)


SONOBIN_ADAPTER = IntegrationAdapterDefinition(
    integration_type="music",
    adapter_type="sonobin",
    config_model=SonoBinConfig,
    contribution_factory=_contributions,
    resource_actions=(SONOBIN_ACTION,),
    resource_loader=_resources,
)
