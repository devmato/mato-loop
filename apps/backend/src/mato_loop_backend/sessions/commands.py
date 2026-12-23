"""Shared command registry and dispatch for chat and messaging."""

import re
from uuid import UUID

from matoloop_relay_protocol.session_commands import SESSION_COMMANDS, SessionCommand

from mato_loop_backend.sessions.assistant_commands import ASSISTANT_COMMAND_PROVIDER
from mato_loop_backend.sessions.command_contracts import (
    Command,
    CommandGroup,
    CommandProvider,
    command_arguments,
)
from mato_loop_backend.sessions.git_commands import GIT_COMMAND_PROVIDER
from mato_loop_backend.sessions.workflow_commands import WORKFLOW_COMMAND_PROVIDER
from mato_loop_backend.settings.models import BUILD_PROFILE_ID, PLAN_PROFILE_ID

_providers: dict[str, CommandProvider] = {}
FORK_COMMAND = Command("fork", "Session kopieren", "In einer unabhängigen Kopie weiterschreiben.", "", icon="call_split")
UNLINK_COMMAND = SessionCommand("unlink", "Kanal trennen", "Verknüpfung mit diesem Kanal lösen.", "link_off")
SESSION_MENU = (
    *SESSION_COMMANDS,
    SessionCommand("personal", "Assistent", "Deinen persönlichen Chat mit dem Assistenten öffnen.", "chat"),
    SessionCommand("work", "Aufgaben", "Laufende Aufgaben, offene Entscheidungen und letzte Ergebnisse anzeigen.", "checklist"),
)
CHANNEL_COMMANDS = (*SESSION_MENU, UNLINK_COMMAND)
GROUP_LABELS: dict[CommandGroup, str] = {
    "chat": "Chat & Session",
    "git-workflows": "Git-Workflows",
    "git-actions": "Weitere Git-Aktionen",
}


def register_command_provider(provider: CommandProvider) -> None:
    names = [name for command in provider.commands for name in (command.name, *command.aliases)]
    existing = {name for command in registered_commands() for name in (command.name, *command.aliases)}
    existing.update(item.name for item in (*CHANNEL_COMMANDS, FORK_COMMAND))
    if (not re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", provider.source)
            or provider.source in _providers or len(names) != len(set(names))
            or any(not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", name) or name in existing for name in names)):
        raise ValueError("Command providers must have unique sources and valid, unique command names")
    _providers[provider.source] = provider


def registered_commands() -> tuple[Command, ...]:
    return tuple(command for provider in _providers.values() for command in provider.commands)


def split_command(content: str) -> tuple[str, str]:
    parts = content.split(maxsplit=1)
    if not parts or not parts[0].startswith("/"):
        return "", ""
    name = parts[0][1:].split("@", 1)[0].casefold().replace("_", "-")
    return name, parts[1] if len(parts) > 1 else ""


def parse_command(content: str) -> Command | None:
    """Resolve commands admitted by the agent runtime (excluding local menu actions)."""
    name, _ = split_command(content)
    return next((item for item in (FORK_COMMAND, *registered_commands())
                 if name == item.name or name in item.aliases), None)


def channel_menu() -> list[tuple[str, list[Command | SessionCommand]]]:
    return [
        (label, [*(CHANNEL_COMMANDS if group == "chat" else ()),
                 *(item for item in registered_commands() if item.group == group)])
        for group, label in GROUP_LABELS.items()
    ]


def channel_command_name(item: Command | SessionCommand, provider: str) -> str:
    return item.name.replace("-", "_") if provider == "telegram" else item.name


def command_profile_id(command: Command | None, profile_id: UUID | None) -> UUID | None:
    return BUILD_PROFILE_ID if command and command.mutates_workspace and profile_id == PLAN_PROFILE_ID else profile_id


async def command_catalog(db, session) -> list[dict]:
    def menu_item(command: Command | SessionCommand, source: str, disabled: str | None = None) -> dict:
        group = command.group if isinstance(command, Command) else "chat"
        return {"name": command.name, "label": command.label, "description": command.description,
                "source": source, "icon": command.icon, "disabledReason": disabled,
                "group": group, "groupLabel": GROUP_LABELS[group],
                "argument": command.argument if isinstance(command, SessionCommand) else "",
                "aliases": command.aliases if isinstance(command, Command) else ()}

    items = [menu_item(command, "session") for command in SESSION_MENU]
    if session.id is not None and session.parent_session_id is None:
        items.append(menu_item(FORK_COMMAND, "session"))
    for provider in _providers.values():
        available = await provider.availability(db, session)
        for command in provider.commands:
            if command.name in available:
                items.append(menu_item(command, provider.source, available[command.name]))
    return sorted(items, key=lambda item: tuple(GROUP_LABELS).index(item["group"]))


async def prepare_command(
    db, session, command: Command, content: str | None = None, *, agent_profile_id: UUID | None = None,
) -> dict:
    from mato_loop_backend.sessions.service import SessionServiceError

    if session.parent_session_id is not None:
        raise SessionServiceError(409, "session.readOnly")
    if command == FORK_COMMAND:
        raise SessionServiceError(422, "validation.invalid", field="content")
    provider = next(provider for provider in _providers.values() if command in provider.commands)
    if provider.prepare_with_profile is not None:
        prepared = await provider.prepare_with_profile(
            db, session, command, content, command_profile_id(command, agent_profile_id or session.agent_profile_id),
        )
    else:
        prepared = await provider.prepare(db, session, command, content)
    arguments = command_arguments(content)
    return {**prepared, "name": command.name, "label": command.label,
            "prompt": prepared.get("prompt", command.instructions + (f"\n\n{arguments}" if arguments else "")),
            "context": {**prepared.get("context", {}), "commandSource": provider.source,
                        "arguments": arguments}}


register_command_provider(GIT_COMMAND_PROVIDER)
register_command_provider(ASSISTANT_COMMAND_PROVIDER)
register_command_provider(WORKFLOW_COMMAND_PROVIDER)
