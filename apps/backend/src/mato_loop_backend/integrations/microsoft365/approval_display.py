from __future__ import annotations

import json
from typing import Any

from mato_loop_backend.permissions.policy import PermissionDisplayItem

LABELS = {
    "title": "Titel", "subject": "Betreff", "body": "Inhalt", "displayName": "Name",
    "status": "Status", "importance": "Wichtigkeit", "start": "Beginn", "end": "Ende",
    "due": "Fällig", "reminder": "Erinnerung", "reminder_on": "Erinnerung aktiviert",
    "categories": "Kategorien", "recurrence": "Wiederholung", "time_zone": "Zeitzone",
    "is_all_day": "Ganztägig", "location": "Ort", "attendees": "Teilnehmende",
    "show_as": "Verfügbarkeit", "reminder_minutes": "Erinnerung vor Beginn (Minuten)",
    "isChecked": "Erledigt", "applicationName": "Anwendung", "externalId": "Externe ID",
    "webUrl": "Adresse", "to": "An", "cc": "Cc", "bcc": "Bcc",
    "body_format": "Format", "pattern": "Muster", "range": "Zeitraum",
    "type": "Art", "interval": "Intervall", "daysOfWeek": "Wochentage",
    "dayOfMonth": "Tag im Monat", "month": "Monat", "firstDayOfWeek": "Erster Wochentag",
    "index": "Position", "startDate": "Startdatum", "endDate": "Enddatum",
    "numberOfOccurrences": "Anzahl", "recurrenceTimeZone": "Zeitzone",
    "dateTime": "Datum und Uhrzeit", "timeZone": "Zeitzone",
    "startDateTime": "Beginn", "dueDateTime": "Fällig", "reminderDateTime": "Erinnerung",
    "isReminderOn": "Erinnerung aktiviert", "isAllDay": "Ganztägig", "showAs": "Verfügbarkeit",
    "organizer": "Organisator", "emailAddress": "E-Mail-Adresse", "address": "Adresse",
    "name": "Name", "isShared": "Geteilt", "isOwner": "Eigentümer",
    "isOnlineMeeting": "Onlinebesprechung", "isCancelled": "Abgesagt", "isOrganizer": "Organisator",
    "hasAttachments": "Hat Anhänge", "contentType": "Inhaltstyp", "size": "Größe (Bytes)",
    "bodyTruncated": "Inhalt gekürzt",
}

VALUES = {
    "notStarted": "Nicht begonnen", "inProgress": "In Bearbeitung", "completed": "Erledigt",
    "waitingOnOthers": "Wartet auf andere", "deferred": "Zurückgestellt",
    "low": "Niedrig", "normal": "Normal", "high": "Hoch",
    "free": "Frei", "tentative": "Mit Vorbehalt", "busy": "Beschäftigt",
    "oof": "Abwesend", "workingElsewhere": "Arbeitet anderswo",
    "daily": "Täglich", "weekly": "Wöchentlich", "absoluteMonthly": "Monatlich",
    "relativeMonthly": "Monatlich nach Wochentag", "absoluteYearly": "Jährlich",
    "relativeYearly": "Jährlich nach Wochentag", "noEnd": "Ohne Ende",
    "endDate": "Bis Datum", "numbered": "Feste Anzahl",
    "monday": "Montag", "tuesday": "Dienstag", "wednesday": "Mittwoch",
    "thursday": "Donnerstag", "friday": "Freitag", "saturday": "Samstag", "sunday": "Sonntag",
    "first": "Erste", "second": "Zweite", "third": "Dritte", "fourth": "Vierte", "last": "Letzte",
    "seriesMaster": "Gesamte Serie", "singleInstance": "Einzeltermin",
    "occurrence": "Serientermin", "exception": "Geänderter Serientermin",
}

ENUM_FIELDS = {
    "status", "importance", "show_as", "showAs", "type", "daysOfWeek", "firstDayOfWeek", "index",
}


def _scalar(value: Any, key: str, null_value: str) -> str:
    if value is None:
        return null_value
    if isinstance(value, bool):
        return "Ja" if value else "Nein"
    if value == "":
        return "(leerer Text)"
    if isinstance(value, str) and key in ENUM_FIELDS:
        return VALUES.get(value, value)
    return str(value)


def fields(values: dict[str, Any], *, prefix: str = "", null_value: str = "Entfernen") -> tuple[PermissionDisplayItem, ...]:
    result: list[PermissionDisplayItem] = []
    for key, value in values.items():
        label = f"{prefix}{LABELS.get(key, key)}"
        if isinstance(value, dict) and value:
            result.extend(fields(value, prefix=label + " · ", null_value=null_value))
        elif isinstance(value, list):
            if all(not isinstance(entry, (dict, list)) for entry in value):
                result.append(PermissionDisplayItem(label, tuple(_scalar(entry, key, null_value) for entry in value), format="list"))
            else:
                for index, entry in enumerate(value, 1):
                    if isinstance(entry, dict):
                        result.extend(fields(entry, prefix=f"{label} · {index} · ", null_value=null_value))
                    else:
                        result.append(PermissionDisplayItem(f"{label} · {index}", json.dumps(entry, ensure_ascii=False), format="code"))
        elif isinstance(value, dict):
            result.append(PermissionDisplayItem(label, "{}", format="code"))
        else:
            result.append(PermissionDisplayItem(label, _scalar(value, key, null_value)))
    return tuple(result)
