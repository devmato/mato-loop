# Debug-Zugang

Administratoren können unter **Einstellungen → Allgemein → Debug-Zugang** einen persönlichen Diagnosezugang aktivieren.

Der Zugang ist schreibgeschützt und fest an das eigene Benutzerkonto gebunden. Er erlaubt das Lesen der eigenen Sessions, Nachrichten, Tool-Ergebnisse, Agent-Läufe, wirksamen Einstellungen und Diagnosedaten. Zusätzlich sind instanzweite Backend-Logs lesbar, auch mit Einträgen zu anderen Benutzern. Zugangsdaten, beliebige Datenbankabfragen und Dateizugriffe sind nicht verfügbar.

## MCP-Client verbinden

1. Öffne **Einstellungen → Allgemein → Debug-Zugang**.
2. Aktiviere den Debug-Zugang und kopiere den Token aus der einmaligen Anzeige.
3. Konfiguriere die angezeigte MCP-Adresse als Streamable-HTTP-Endpunkt.
4. Verwende den Token als Bearer-Token.

Der Token wird nur als Hash gespeichert. Nach dem Schließen des Dialogs kann er nicht erneut angezeigt werden. **Token erneuern** ersetzt ihn sofort.

!!! warning
    Der Token erlaubt das Lesen potenziell vertraulicher eigener Chat-, Kontext- und Tool-Inhalte sowie instanzweiter Backend-Logs. Speichere ihn nur im Secret-Speicher des verwendeten MCP-Clients.

## Diagnoseaufzeichnung

Solange der Debug-Zugang aktiv ist, zeichnet MatoLoop Ereignisse für Runs, Modellanfragen und Tool-Ausführungen deines Kontos auf. Beim Start einer Modellanfrage erfasst MatoLoop die Anzahl der Nachrichten und Tools, nicht den vollständigen Modellkontext oder die Tool-Schemas. Außerdem siehst du Laufzeiten, Tokenverbrauch, Wiederholungen und kontrollierte Fehlerdaten. Zugangsdaten und rohe Provider-Antworten werden nicht aufgezeichnet. Ältere Aufzeichnungen können bis zum Ende ihrer Aufbewahrungsfrist noch Modellkontext und Tool-Schemas enthalten.

Wenn eine Modellanfrage scheitert, frag mit `get_diagnostics` nach `event_type: model.failed` und der `run_id`. Bei Provider-Fehlern siehst du den MatoLoop-Fehlercode (`errorCode`) und, falls vorhanden, den HTTP-Status (`statusCode`) sowie die gefilterte Provider-Kennung (`providerErrorCode`, `providerErrorType`). Nicht übernommene Werte erscheinen als `unrecognized`. In `model.transportFailed` siehst du auch die Retry-Entscheidung und gegebenenfalls das WebSocket-Fehlerereignis und die Wartezeitvorgabe des Providers. Rohe Provider-Antworten werden nicht gespeichert.

Bei einer Kontextkomprimierung frag mit `get_diagnostics` nach `event_type: context.compaction.attempt`. `prefix` zeigt, ob MatoLoop den Anfang der Chatanfrage wiederverwendet hat. Bei einem Textauszug nennt `prefixSkipReason` den Grund. Ob der Provider tatsächlich Tokens aus dem Cache genutzt hat, erkennst du an `cachedInputTokens`. Ein fehlender Wert bedeutet nicht null.

## Sprachgespräche untersuchen

**Bei aktivem Debug-Zugang können vertrauliche Gesprächsinhalte gespeichert werden.** Dazu gehören erkannte Sätze, Werkzeugargumente, Suchtreffer und Antworttexte. Auch nach der Pseudonymisierung können persönliche Angaben enthalten sein. MatoLoop speichert kein Audio. Erkannte Zugangsdaten, Antworten auf Freigaben, Bestätigungen und Rückfragen des Arbeitsagenten sind von den neuen Gesprächsdetails ausgenommen.

### Missverständnisse nachvollziehen

1. Aktiviere den Debug-Zugang **vor** dem Test und starte ein neues Sprachgespräch. Eine nachträgliche Aufzeichnung ist nicht möglich.
2. Suche mit `get_diagnostics` nach deiner `session_id` und `component: voice`. Zusammen gehören Ereignisse mit derselben `correlationId` (Anruf) und `turnId` (Gesprächsbeitrag).
3. Rufe `get_diagnostic_event` mit der jeweiligen `id` als `event_id` auf. Im JSON unter `content` zeigt `voice.decision` den erkannten Wortlaut (`details.transcript`), das Werkzeug (`name`) und die geprüften Argumente (`details.arguments`). Für ignorierte Hintergrundgeräusche wird kein Wortlaut protokolliert. Die Entscheidung allein belegt noch keine Ausführung.
4. Vergleiche damit `voice.lookup`: Unter `details` findest du je nach Suche Treffer, Namensvorschläge oder die Fakten und die daraus formulierte Antwort. Bei Benachrichtigungen siehst du nur die Anzahl, nicht die Nachrichtentexte.

### Wartezeiten im Sprachgespräch untersuchen

1. Aktiviere den Debug-Zugang vor dem Gespräch. Rufe danach `get_diagnostics` mit `session_id` und `event_type: voice.speech_stopped` auf. Verwende die `correlationId` des Treffers als `correlation_id` für den ganzen Anruf, auch bei einem Sessionwechsel.
2. Gruppiere die Ereignisse nach `turnId`. `voice.transcribed` und `voice.route` zeigen Spracherkennung und Entscheidung. `voice.navigation` nennt Gründe für eine Rückfrage oder einen abgelehnten Wechsel. `handoffMs` in `voice.task_dispatched` misst nur die Auftragsübergabe. Bei `voice.acknowledgement` steht `delayed` für einen neutralen Hinweis vor der Annahme und `requested` für einen angeforderten Hinweis danach. Beides belegt noch keine hörbare Wiedergabe. Ohne geplanten Hinweis entfällt das Ereignis.
3. Vergleiche je `playbackId` den ersten Audioblock (`voice.audio_started`) mit der Wiedergabemeldung des Geräts (`voice.playback_started`). `speechStoppedToClientMs` zählt ab dem erkannten Sprechende bis die Meldung beim Server eintrifft, einschließlich Rückweg. `voice.playback_ended` zeigt auch Unterbrechungen.
4. Fehlt ein Ergebnis, prüfe die `run_id`: `voice.result_preparing` zeigt den Beginn der Sprachaufbereitung und `voice.result_prepared` die Art der Ausgabe. Bei `voice.result_deferred` bedeutet `superseded`, dass eine neuere Anfrage die Ansage ersetzt hat. `voice.result_announced` folgt erst nach dem letzten bestätigten Abschnitt. `voice.disconnected` zeigt das Verbindungsende.

Die Messung erfasst nicht den Schall am Lautsprecher. Bei WebRTC im Browser wird der Start anhand eines frischen Audiosignals und der laufenden Wiedergabe geschätzt. Bei nativem WebRTC auf dem iPhone fehlt die Meldung vom Gerät. Der Start beim Anbieter belegt nicht, wann du die Antwort gehört hast. Die Zeitmessung speichert weder Ton noch zusätzliche Transkripte.

## Fehler beim Vorlesen untersuchen

Die Sprachdiagnose erfasst den Text, den MatoLoop nach der Aufbereitung an die Sprachausgabe übergibt. Bei angeforderten Chat- und Projektlisten findest du die Abschnitte unter `origin: navigation`. Vergleiche sie über die `turnId` mit den Suchtreffern in `voice.lookup`. Freigabe- und Bestätigungsfragen, Auswahlfragen, Rückfragen des Arbeitsagenten, private Benachrichtigungen und erkannte Zugangsdaten sind ausgenommen.

1. Rufe über MCP `get_diagnostics` mit deiner `session_id` und `event_type: voice.tts_input` auf.
2. Gruppiere die Treffer nach `speechId` und sortiere sie nach `segment`, beginnend mit 1. Mit der `run_id` kannst du auf einen Auftrag eingrenzen.
3. Rufe pro Treffer `get_diagnostic_event` mit der `id` als `event_id` auf. Im JSON unter `content` steht der gesendete Abschnitt in `text`. Vergleiche ihn mit der Chatantwort und dem Gehörten. Die Übermittlung belegt nicht, dass der Abschnitt vollständig abgespielt wurde.

## Langsame Aktionen untersuchen

- **Home öffnen:** `get_diagnostics` mit `event_type: frontend.homeOpen` misst vom Klick auf **Home** oder das Logo bis zum nächsten Bildaufbau nach Bereitstellung der Liste oder des Leerzustands. `warm` nutzt eine vorhandene Liste, `cold` wartet auf Daten. Ohne zugehörigen Klick starten `mountWarm` und `mountCold` erst beim Aufbau der Home-Komponente. Über `actionId` findest du die erste Browser-Anfrage (`frontend.request`, Variante `home`), über deren `correlationId` gegebenenfalls den Server-Abruf (`http.request`, Route `/sessions/home`). Eine Hintergrundaktualisierung kann länger dauern als die Anzeige.
- **Hänger beim Sessionwechsel:** Suche mit `get_diagnostics` nach `event_type: frontend.sessionLoad` und dem Zeitraum (`since` und `until` mit Zeitzone). `phase` zeigt, wo der Wechsel wartete: erster Abruf (`request`), Abgleich der Vorschau (`verification`), ältere Seiten (`history`) oder Anzeige einschließlich Nachrichtensprung (`position`). Nach 5 Sekunden ohne Fortschritt meldet der Browser `slow`, nach 10 Sekunden `timeout`. Bei einem Abbruch steht `cancelled`, bei einem Fehler `failed` und bei nachträglichem Fortschritt nach `slow` steht `recovered`. `errors_only` erfasst davon nur `timeout` und `failed`.
- **Server und Anzeige vergleichen:** Suche mit `action_id` nach der `actionId` des Wechsels. `http.request` zeigt stichprobenartig, wann der Server die erste Antwort erstellt hat, `frontend.request` den Abschluss im Browser und `frontend.sessionOpen` die sichtbare Ansicht. Bei einer Vorschau kann die Anzeige vor der Antwort liegen. Die `X-Request-ID` aus dem Netzwerk-Tab kannst du auch als `correlation_id` suchen. Fehlende Messwerte allein beweisen keinen Übertragungsfehler.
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
