"""Session menu entries shared with the standalone Teams app package generator."""

from dataclasses import dataclass


@dataclass(frozen=True)
class SessionCommand:
    name: str
    label: str
    description: str
    icon: str
    argument: str = ""
    teams_menu: bool = False


SESSION_COMMANDS = (
    SessionCommand("new", "Neue Session", "Eine neue Session beginnen.", "add", teams_menu=True),
    SessionCommand("sessions", "Sessions finden", "Nach einer Session suchen oder sie auswählen.", "list", teams_menu=True),
    SessionCommand("use", "Session wechseln", "Die Session mit dieser ID öffnen.", "switch_access_shortcut", "<ID>"),
    SessionCommand("current", "Aktuelle Session", "Titel und ID der aktuellen Session anzeigen.", "chat", teams_menu=True),
    SessionCommand("stop", "Antwort stoppen", "Die laufende Antwort stoppen.", "stop"),
    SessionCommand("help", "Befehlshilfe", "Alle verfügbaren Befehle anzeigen.", "help_outline", teams_menu=True),
)
