from collections.abc import Mapping
from dataclasses import dataclass

from mato_loop_backend.settings.models import (
    BUILD_PROFILE_ID,
    INTERACTIVE_PROFILE_ID,
    AgentProfile,
    ToolExecutionPolicy,
    ToolPermissionPreset,
)
from mato_loop_backend.tools.actions import ToolAction, ToolActionCategory


@dataclass(frozen=True)
class PermissionPreset:
    label: str
    automatic_categories: frozenset[ToolActionCategory]


PRESETS: dict[ToolPermissionPreset, PermissionPreset] = {
    "ask_all": PermissionPreset("Alles bestätigen", frozenset()),
    "balanced": PermissionPreset("Ausgewogen", frozenset()),
    "ask_changes": PermissionPreset("Komfortabel", frozenset({"read", "read_sensitive"})),
    "ask_delete": PermissionPreset("Automatisch außer Löschen", frozenset({"read", "read_sensitive", "write"})),
    "auto_all": PermissionPreset("Vollautomatisch", frozenset({"read", "read_sensitive", "write", "delete"})),
}

CATEGORY_LABELS: dict[ToolActionCategory, str] = {
    "read": "Lesen", "read_sensitive": "Sensible Zugriffe", "write": "Schreiben", "delete": "Löschen",
}

AUTOMATIC_ACTION_GROUPS = {
    "Öffentliche Recherche und Downloads in die Session": ("network.search", "network.fetch"),
    "Sessions lesen und durchsuchen (ohne sensible Zugriffe)": ("session.read", "session.search"),
    "Memories lesen": ("memory.read",),
    "Session-Dateien lesen, bearbeiten und organisieren": ("session.files.read", "session.files.write"),
    "Dateien bereitstellen": ("file.provide",),
    "Interaktive Ansichten erstellen": ("session.files.render_html",),
    "Bilder erzeugen und bearbeiten": ("media.generate.image", "media.edit.image"),
    "Videos erzeugen": ("media.generate.video",),
    "Sprache und Audio erzeugen und transkribieren": ("media.generate.speech", "media.generate.audio", "media.transcribe.audio"),
    "Skills laden": ("skills.load",),
    "Tool-Ergebnisse dieser Session nachlesen": ("session.tool_result.read",),
    "Shell-Hintergrundjobs dieser Session stoppen": ("shell.job.stop",),
    "Aktuelle Aufgabe automatisch fortsetzen": ("agent.wakeup",),
    "Computer anzeigen": ("execution_agent.list",),
}
AUTOMATIC_CAPABILITIES = frozenset(capability for group in AUTOMATIC_ACTION_GROUPS.values() for capability in group)

BUILD_AUTOMATIC_GROUPS = {
    "Build: Sessions anlegen und Aufgaben übergeben, Projekte anlegen": ("session.handoff", "project.create"),
    "Build: Automationen lesen, erstellen, ändern und starten": (
        "automation.read", "automation.create", "automation.update", "automation.run",
    ),
}
BUILD_AUTOMATIC = frozenset(capability for group in BUILD_AUTOMATIC_GROUPS.values() for capability in group)

CONFIRMATION_ACTION_GROUPS = {
    "Variablen und Secrets verwenden": ("secrets.access",),
    "Geschützte Tool-Ergebnisse an andere Integrationen weitergeben": ("secrets.forward",),
    "Browser verwenden (außer in Build und Interactive)": ("browser.use",),
    "Browser-Python ausführen (außer in Build und Interactive)": ("browser.code",),
    "Private Übergaben an öffentliche Ziele freigeben": ("session.handoff_release",),
    "Sessions übergeben und Projekte anlegen (außer in Build)": ("session.handoff", "project.create"),
}
CONFIRMATION_CAPABILITIES = frozenset(capability for group in CONFIRMATION_ACTION_GROUPS.values() for capability in group)


def preset_policy(preset: ToolPermissionPreset, category: ToolActionCategory, capability: str | None = None, *, profile: AgentProfile | None = None) -> ToolExecutionPolicy:
    if (capability in BUILD_AUTOMATIC and profile is not None
            and (profile.base_profile_id or profile.id) == BUILD_PROFILE_ID and preset != "ask_all"):
        return ToolExecutionPolicy.AUTO
    if capability in {"browser.use", "browser.code"}:
        build = profile is not None and (profile.base_profile_id or profile.id) in {BUILD_PROFILE_ID, INTERACTIVE_PROFILE_ID}
        return ToolExecutionPolicy.AUTO if build and preset != "ask_all" else ToolExecutionPolicy.ASK
    if capability in CONFIRMATION_CAPABILITIES:
        return ToolExecutionPolicy.ASK
    automatic = category in PRESETS[preset].automatic_categories or (
        preset != "ask_all" and capability in AUTOMATIC_CAPABILITIES
    )
    return ToolExecutionPolicy.AUTO if automatic else ToolExecutionPolicy.ASK


def preset_catalog(actions: Mapping[str, ToolAction]) -> list[dict]:
    from mato_loop_backend.integrations.registry import integration_adapters

    actions = {**{action.capability: action for adapter in integration_adapters() for action in adapter.resource_actions}, **actions}
    return [
        {
            "value": key, "label": preset.label,
            "baseline": [
                {"category": category, "label": label, "policy": preset_policy(key, category)}
                for category, label in CATEGORY_LABELS.items()
            ],
            "additionalPermissions": [
                label for label, capabilities in AUTOMATIC_ACTION_GROUPS.items()
                if any(
                    preset_policy(key, actions[capability].category) != preset_policy(key, actions[capability].category, capability)
                    for capability in capabilities
                )
            ] + [
                label for label, capabilities in BUILD_AUTOMATIC_GROUPS.items()
                if key != "ask_all" and any(actions[c].category not in preset.automatic_categories for c in capabilities)
            ],
            "additionalConfirmations": [
                label for label, capabilities in CONFIRMATION_ACTION_GROUPS.items()
                if any(
                    preset_policy(key, actions[capability].category) != preset_policy(key, actions[capability].category, capability)
                    for capability in capabilities
                )
            ],
        }
        for key, preset in PRESETS.items()
    ]
