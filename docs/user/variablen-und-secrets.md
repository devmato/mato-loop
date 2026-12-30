# Variablen und Secrets

**Variablen & Secrets** in der Seitenleiste verwaltet persönliche Werte benutzerweit. Namen und Beschreibungen helfen dem Agenten bei der Auswahl; Zugangsdaten gehören ausschließlich in das Wertfeld.

## Gespeicherte Werte verwalten

1. Wähle **Variable hinzufügen**.
2. Gib einen eindeutigen Namen, optional eine Beschreibung und den Wert ein.
3. Aktiviere für Zugangsdaten **Als Secret schützen** und speichere.

Normale Variablen zeigen ihren Wert an; ein Modell kann ihn nach der Freigabe lesen. Secrets sind nach dem Speichern ausgeblendet und werden dem Modell nicht als Klartext zurückgegeben. Namen sind ohne Beachtung der Groß-/Kleinschreibung eindeutig. Werte liegen verschlüsselt im Credential-Speicher und gehören nur deinem Konto.

Beim Bearbeiten eines Secrets kannst du **Neuer Wert (optional)** leer lassen, um den gespeicherten Wert zu erhalten. Für einen Austausch gibst du einen neuen Wert ein. Löschen benötigt eine Bestätigung und kann spätere davon abhängige Tool-Aufrufe verhindern; bereits erfolgte externe Verwendung lässt sich dadurch nicht rückgängig machen.

Unter **Automatischer Zugriff** legst du für jede Variable und jedes Secret fest, wann MatoLoop beim Abrufen oder Verwenden nachfragt. Das gilt auch bei der Übergabe an eine Shell oder an eine lokale MCP-Verbindung mit verknüpften Einträgen:

- **Deaktiviert** (Standard): Alle Modelle benötigen eine Freigabe.
- **Nur private Modelle**: Private Modelle greifen ohne Rückfrage zu; öffentliche Modelle brauchen eine Freigabe.
- **Alle Modelle**: Private und öffentliche Modelle greifen ohne Rückfrage zu. Wähle das nur, wenn beide den Eintrag verwenden dürfen.

Mit **Einmal erlauben** gibst du die angezeigten Einträge nur für diesen Aufruf frei. Über den Pfeil kannst du **Für diesen Lauf erlauben** oder **Für Session erlauben** wählen. Die Session-Freigabe gilt nur für diese Einträge, den aktuellen Modell-Vertrauensstatus und das Agentenprofil. Andere Einträge sind nicht mit freigegeben. Eine Zugriffsfreigabe ersetzt keine Freigabe für die eigentliche Aktion und hebt keine Toolsperren auf.

## Mehrere Zugangsdaten für Skills verwenden

Wenn ein Skill einen Basisnamen für Secrets vorgibt, kannst du den Namen direkt verwenden oder ihn um einen Unterstrich und einen Zusatz erweitern. So passen etwa `API_TOKEN` und `API_TOKEN_ARBEIT` beide zum Basisnamen `API_TOKEN`.

Beschreibe, für welches Konto, welche Ressourcen und welche Aufgaben der Eintrag gedacht ist, etwa „CI-Logs für `firma/app`, nur lesen“. Bei einem Dienst mit mehreren Instanzen gib die genaue Basis-URL samt etwaigem Unterpfad auf einer eigenen Zeile an, etwa `URL: https://git.firma.example/forgejo`. Der Agent berücksichtigt die Beschreibung auch bei einem einzigen Treffer und fragt bei unklarer Auswahl nach dem **Namen**, nicht nach dem Wert. Die Beschreibung schränkt die tatsächlichen Rechte des Tokens nicht ein.

## Geschützte Rückfragen

Benötigt ein Tool ein Passwort oder einen Token, kann MatoLoop eine geschützte Rückfrage anzeigen. Der Wert wird im Backend aufgelöst; der Agent erhält eine undurchsichtige Referenz für ausdrücklich dafür geeignete Tool-Felder, etwa eine Prozessumgebung oder Verbindungskonfiguration. Die Referenz selbst ersetzt keine Aktionsfreigabe.

- Eine einmalige Eingabe bleibt standardmäßig nur im aktuellen Lauf verfügbar und verschwindet mit dessen Ende.
- **Für diese Session merken** behält einen ausgefüllten Wert in Session-Arbeitsspeicher für spätere Läufe. Ein Backend-Neustart verliert diese temporären Werte.
- Wenn **Dauerhaft speichern** angeboten wird, kannst du einen ausgefüllten Wert direkt unter **Variablen & Secrets** ablegen. Passe den vorgeschlagenen Namen bei Bedarf an und ergänze optional eine Beschreibung. Lass für Zugangsdaten **Als Secret schützen** aktiviert. Erst **Fertig** speichert. Bereits vorhandene Namen werden nicht überschrieben.

Unter **Session > Freigaben** siehst du auch die Namen der aktuell für diese Session gemerkten Variablen und Secrets, niemals deren Werte. Über den Papierkorb kannst du einzelne Werte nach Bestätigung löschen; ihre bisherigen Referenzen werden dadurch ungültig. Bereits gestartete Aktionen werden nicht rückgängig gemacht. Diese Einträge erteilen keine Aktionsrechte; **Alle Session-Freigaben widerrufen** entfernt die gemerkten Werte nicht.

Nach abgelehnter Anmeldung kann der Agent betroffene Zugangsdaten ausdrücklich neu abfragen. Mit **Fertig** werden deren bisherige Referenzen ungültig, auch wenn du das jeweilige Feld auslässt. Neue Werte gelten wieder nur für den Lauf, sofern du nicht erneut **Für diese Session merken** auswählst. Abbrechen behält die bisherigen Werte.

Mit **Fertig** kannst du auch nur einen Teil der Felder beantworten oder alle auslassen. Nur ausgefüllte Felder erzeugen Referenzen oder gespeicherte Werte. Eine leere Speicherrückfrage legt nichts an und verändert nichts. Ein ausgelassener benötigter Wert blockiert die davon abhängige Arbeit; er wird nicht geraten. Sende eine geänderte Arbeitsanweisung als normale Nachricht, nicht in einem Credential-Feld.

## Administratorzugriff

Unter **Einstellungen > Computer > Geräte > Verwalten > Einstellungen > sudo-Passwort** kannst du ein eigenes Secret als Standard für diesen Computer zuordnen. Es wird für native Linux-Updates und Admin-Ausführungen verwendet. Im Chat gelten weiterhin die Secret-Zugriffsregeln und die Freigabe der konkreten Aktion. Explizite Passwortreferenzen und temporäre Lauf-/Session-Passwörter haben Vorrang. Das Entfernen des Computers oder der Zuordnung löscht das persönliche Secret nicht.

Fehlt bei einer Administratoraktion ein Passwort und ist kein passwortloses sudo verfügbar, öffnet MatoLoop die geschützte Eingabe direkt und setzt danach mit der Aktionsfreigabe fort. Überspringen oder Abbrechen stoppt diesen Aufruf. Der Agent kann Zugangsdaten weiterhin vorab oder gemeinsam abfragen; auch dabei wird ein vorhandenes sudo-Passwort wiederverwendet, sofern er nicht ausdrücklich eine Neueingabe anfordert.

Ein geschütztes Administratorpasswort ist an den ausgewählten eigenen Computer gebunden. Eingeben, Auswählen oder **Für diese Session merken** dient nur der Authentifizierung und erzeugt keine Zugriffsrechte. Administratoraktionen werden unabhängig davon nach den wirksamen Regeln und passenden Freigaben geprüft: Dateifreigaben gelten für exakte Pfade, Shell-Freigaben für exakte Befehle samt Computer, Arbeitsverzeichnis, Umgebung und Administrator-Einstellung.

Diese Rechte überstimmen weder deaktivierte Aktionen noch Computer-/Pfadgrenzen. Ein abgelehntes Passwort kann erneut geschützt angefragt werden. Das Betriebssystem bleibt für sudo-Rechte zuständig; der Agent wird dadurch nicht dauerhaft als Administratordienst betrieben.

!!! warning "Verwendung ist keine Sandbox"
    Ein autorisierter Prozess oder externer Dienst erhält den tatsächlich verwendeten Wert. Ausgabe wird gefiltert, aber ein Programm kann Werte umformen oder speichern. Prüfe daher Tool-Ziel und Rechte; trage Secrets nicht in gewöhnliche Chat-, Persona-, Skill- oder Beschreibungsfelder ein.

Siehe [Freigaben](freigaben-und-datenfreigabe.md) und [Datensicherung](betrieb-und-datensicherung.md#zu-sichernde-daten) für Berechtigungen und den zugehörigen Verschlüsselungsschlüssel.
