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

Solange der Debug-Zugang aktiv ist, zeichnet MatoLoop Ereignisse für Runs, Modellanfragen und Tool-Ausführungen deines Kontos auf. Beim Start einer Modellanfrage erfasst MatoLoop die Anzahl der Nachrichten und Tools, nicht den vollständigen Modellkontext oder die Tool-Schemas. Außerdem siehst du Laufzeiten, Tokenverbrauch, Wiederholungen und kontrollierte Fehlerdaten. Zugangsdaten und rohe Provider-Antworten werden nicht aufgezeichnet. Ältere Aufzeichnungen können bis zum Ende ihrer Aufbewahrungsfrist noch Modellkontext und Tool-Schemas enthalten.

Wenn eine Modellanfrage scheitert, frag mit `get_diagnostics` nach `event_type: model.failed` und der `run_id`. Bei Provider-Fehlern siehst du den MatoLoop-Fehlercode (`errorCode`) und, falls vorhanden, den HTTP-Status (`statusCode`) sowie die gefilterte Provider-Kennung (`providerErrorCode`, `providerErrorType`). Nicht übernommene Werte erscheinen als `unrecognized`. In `model.transportFailed` siehst du auch die Retry-Entscheidung und gegebenenfalls das WebSocket-Fehlerereignis und die Wartezeitvorgabe des Providers. Rohe Provider-Antworten werden nicht gespeichert.

Für Sprachsessions zeigen `voice.*`-Ereignisse unter anderem die Zeit von der erkannten Sprechpause bis zum Start des Audio-Puffers sowie die Wartezeit auf Aufgabenansagen. Die Erkennung der Sprechpause und die tatsächliche Wiedergabe auf deinem Gerät sind darin nicht enthalten. Die Sprachdiagnose speichert weder Audio noch Transkripte oder Tool-Argumente.

## Langsame Aktionen untersuchen

- **Home öffnen:** `get_diagnostics` mit `event_type: frontend.homeOpen` misst vom Klick auf **Home** oder das Logo bis zum nächsten Bildaufbau nach Bereitstellung der Liste oder des Leerzustands. `warm` nutzt eine vorhandene Liste, `cold` wartet auf Daten. Ohne zugehörigen Klick starten `mountWarm` und `mountCold` erst beim Aufbau der Home-Komponente. Über `actionId` findest du die erste Browser-Anfrage (`frontend.request`, Variante `home`), über deren `correlationId` gegebenenfalls den Server-Abruf (`http.request`, Route `/sessions/home`). Eine Hintergrundaktualisierung kann länger dauern als die Anzeige.
- **Einen Hänger eingrenzen:** Frag mit `get_diagnostics` nach dem betroffenen Zeitraum (`since` und `until`, jeweils mit Zeitzone). Nutze `component: frontend` für Browser-Messungen oder `event_type: http.request` mit `route: /sessions/{session_id}` (ohne `/api`) für Server-Abrufe. Eine vorhandene `X-Request-ID` aus dem Netzwerk-Tab kannst du als `correlation_id` suchen. Eine Zuordnung ist nur möglich, wenn passende Ereignisse aufgezeichnet wurden.
- **Versionen vergleichen:** Nutze `get_performance_summary`, zum Beispiel mit `action: sessionOpen` oder `component: http` und `metric: historyPageMs`. Vergleiche dieselbe Aktion und Variante unter ähnlicher Last. Prüfe Fallzahl und `truncated`. HTTP-Vergleichsstichproben (`comparison`) werden unabhängig von der Dauer gezogen, aber je Backend-Prozess begrenzt. Andere HTTP-Stichproben (`operational`) sowie Browser-Klicks ab 40 ms und Hauptthread-Blockierungen ab 50 ms (`clientSlow`) zeigen nur beobachtete Anzahlen und Maxima; Durchschnitt, Median und P95 fehlen absichtlich. Bei regulären Browser-Stichproben (`client`) hängt die Abdeckung von Browser und Aufzeichnungslimits ab. P95 wird für Vergleichsgruppen erst ab 20 Werten angezeigt.

Browserzeiten ergänzen Server- und Datenbankzeiten, messen aber nicht zuverlässig die reine Netzwerklaufzeit. Der Browser sendet kleine Messpakete nur bei aktivem Debug-Zugang. Sie enthalten keine Chat-, Eingabe- oder Tool-Inhalte, keine vollständigen URLs und keine Dateipfade. Bei Ausfall oder Überlastung können Messwerte fehlen, der Chat läuft weiter. Bei mehreren Geräten oder nach einem Update kannst du die Backend-Version und, sofern vorhanden, die Browser-Buildkennung getrennt betrachten.

Das **Debug-Speicherbudget (MB)** unter **Debug-Zugang** gilt für alle Diagnoseaufzeichnungen der Instanz und beträgt standardmäßig 1.000 MB. Bei Platzmangel werden die ältesten Einträge zuerst gelöscht, auch wenn sie zu einem anderen Admin gehören. Senkst du das Budget, kann das sofort Einträge löschen. Spätestens nach 14 Tagen werden Einträge unabhängig vom Budget entfernt.

Ein Ereignis, das allein größer als das ganze Budget ist, wird nur als Metadateneintrag gespeichert, sofern dafür noch Platz ist. Große gespeicherte Inhalte kannst du mit `get_diagnostic_event` seitenweise lesen. Gelöschte oder zuvor gekürzte Daten werden nicht wiederhergestellt.

## Backend-Logs lesen

Das MCP-Tool `get_backend_logs` liefert die letzten 100 Backend-Logeinträge. Mit `limit` sind bis zu 500 Einträge abrufbar; `logger_name` filtert einen Logger samt Unterloggern und `level` die Mindestschwere (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`). Die Ausgabe ist auf 50.000 Zeichen begrenzt; `truncated` zeigt eine Kürzung durch dieses Limit an. Die Einträge stehen in zeitlicher Reihenfolge.

MatoLoop speichert die Backend-Anwendungslogs unabhängig vom Debug-Zugang unter `<Datenverzeichnis>/logs/backend.log` mit einer rotierenden Sicherung, jeweils maximal 1 MiB. Ältere Einträge werden bei der Rotation ersetzt. HTTP-Zugriffslogs und externe SDK-Logs gehören nicht dazu. MCP-Anmeldefehler enthalten die betroffene Phase, Fehlerklassen und Validierungsfelder ohne Eingabewerte.

## Zugriff beenden

Das Deaktivieren macht den Token sofort ungültig und beendet die weitere Diagnoseaufzeichnung. Bereits aufgezeichnete Daten bleiben im Rahmen des Speicherbudgets und der Aufbewahrungsfrist erhalten und sind nach einer erneuten Aktivierung wieder verfügbar.

Der MCP funktioniert nur bei laufendem MatoLoop-Backend und erreichbarer Datenbank. Deren Totalausfall gehört nicht zum Umfang dieses Zugangs.
