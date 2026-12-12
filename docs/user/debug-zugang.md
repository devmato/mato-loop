# Debug-Zugang

Administratoren können unter **Einstellungen → Debug-Zugang** einen persönlichen Diagnosezugang aktivieren.

Der Zugang ist schreibgeschützt und fest an das eigene Benutzerkonto gebunden. Er erlaubt das Lesen der eigenen Sessions, Nachrichten, Tool-Ergebnisse, Agent-Läufe, wirksamen Einstellungen und Diagnosedaten. Zusätzlich sind instanzweite Backend-Logs lesbar, auch mit Einträgen zu anderen Benutzern. Zugangsdaten, beliebige Datenbankabfragen und Dateizugriffe sind nicht verfügbar.

## MCP-Client verbinden

1. Öffne **Einstellungen → Debug-Zugang**.
2. Aktiviere den Debug-Zugang und kopiere den Token aus der einmaligen Anzeige.
3. Konfiguriere die angezeigte MCP-Adresse als Streamable-HTTP-Endpunkt.
4. Verwende den Token als Bearer-Token.

Der Token wird nur als Hash gespeichert. Nach dem Schließen des Dialogs kann er nicht erneut angezeigt werden. **Token erneuern** ersetzt ihn sofort.

!!! warning
    Der Token erlaubt das Lesen potenziell vertraulicher eigener Chat-, Kontext- und Tool-Inhalte sowie instanzweiter Backend-Logs. Speichere ihn nur im Secret-Speicher des verwendeten MCP-Clients.

## Diagnoseaufzeichnung

Solange der Debug-Zugang aktiv ist, zeichnet MatoLoop strukturierte Ereignisse für Runs, Modellanfragen und Tool-Ausführungen des Kontos auf. Dazu gehören der tatsächlich vorbereitete Modellkontext, angebotene Tool-Schemas, Laufzeiten, Tokenverbrauch, Wiederholungen und kontrollierte Fehlerdaten. Zugangsdaten und rohe Provider-Antworten werden nicht aufgezeichnet.

Wenn eine Modellanfrage scheitert, frag mit `get_diagnostics` nach `event_type: model.failed` und der `run_id`. Bei Provider-Fehlern siehst du den MatoLoop-Fehlercode (`errorCode`) und, falls vorhanden, den HTTP-Status (`statusCode`) sowie die gefilterte Provider-Kennung (`providerErrorCode`, `providerErrorType`). Nicht übernommene Werte erscheinen als `unrecognized`. In `model.transportFailed` siehst du auch die Retry-Entscheidung und gegebenenfalls das WebSocket-Fehlerereignis und die Wartezeitvorgabe des Providers. Rohe Provider-Antworten werden nicht gespeichert.

Für Sprachsessions zeigen `voice.*`-Ereignisse unter anderem die Zeit von der erkannten Sprechpause bis zum Start des Audio-Puffers sowie die Wartezeit auf Aufgabenansagen. Die Erkennung der Sprechpause und die tatsächliche Wiedergabe auf deinem Gerät sind darin nicht enthalten. Die Sprachdiagnose speichert weder Audio noch Transkripte oder Tool-Argumente.

Für langsame Sessionabrufe frag mit `get_diagnostics` nach `event_type: http.request` und `route: /sessions/{session_id}` (ohne `/api`). Grenz bei Bedarf über `since` und `until` (ISO-Zeitstempel mit Zeitzone) oder `session_id` ein. Wenn im Netzwerk-Tab ein `X-Request-ID`-Antwortheader steht, kannst du seinen Wert direkt als `correlation_id` suchen. Pro Backend-Prozess werden je Minute bis zu 30 Abrufe ab 250 ms und bis zu sechs schnellere Vergleichswerte erfasst. Der Eintrag zeigt unter anderem Datenbank- und Antwortzeiten, aber keine Chattexte, vollständigen URLs oder rohen Anfrageparameter. Browser- und Netzwerkzeit sind nicht enthalten.

Das **Debug-Speicherbudget (MB)** unter **Debug-Zugang** gilt für alle Diagnoseaufzeichnungen der Instanz und beträgt standardmäßig 1.000 MB. Bei Platzmangel werden die ältesten Einträge zuerst gelöscht, auch wenn sie zu einem anderen Admin gehören. Senkst du das Budget, kann das sofort Einträge löschen. Spätestens nach 14 Tagen werden Einträge unabhängig vom Budget entfernt.

Ein Ereignis, das allein größer als das ganze Budget ist, wird nur als Metadateneintrag gespeichert, sofern dafür noch Platz ist. Große gespeicherte Inhalte kannst du mit `get_diagnostic_event` seitenweise lesen. Gelöschte oder zuvor gekürzte Daten werden nicht wiederhergestellt.

## Backend-Logs lesen

Das MCP-Tool `get_backend_logs` liefert die letzten 100 Backend-Logeinträge. Mit `limit` sind bis zu 500 Einträge abrufbar; `logger_name` filtert einen Logger samt Unterloggern und `level` die Mindestschwere (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`). Die Ausgabe ist auf 50.000 Zeichen begrenzt; `truncated` zeigt eine Kürzung durch dieses Limit an. Die Einträge stehen in zeitlicher Reihenfolge.

MatoLoop speichert die Backend-Anwendungslogs unabhängig vom Debug-Zugang unter `<Datenverzeichnis>/logs/backend.log` mit einer rotierenden Sicherung, jeweils maximal 1 MiB. Ältere Einträge werden bei der Rotation ersetzt. HTTP-Zugriffslogs und externe SDK-Logs gehören nicht dazu. MCP-Anmeldefehler enthalten die betroffene Phase, Fehlerklassen und Validierungsfelder ohne Eingabewerte.

## Zugriff beenden

Das Deaktivieren macht den Token sofort ungültig und beendet die weitere Diagnoseaufzeichnung. Bereits aufgezeichnete Daten bleiben im Rahmen des Speicherbudgets und der Aufbewahrungsfrist erhalten und sind nach einer erneuten Aktivierung wieder verfügbar.

Der MCP funktioniert nur bei laufendem MatoLoop-Backend und erreichbarer Datenbank. Deren Totalausfall gehört nicht zum Umfang dieses Zugangs.
