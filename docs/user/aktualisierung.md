# MatoLoop aktualisieren

Arbeite in den bestehenden Produktionsprojekten. Die [Vorlagen unter `deploy/`](betrieb-und-datensicherung.md#erstinstallation) sind nur für neue Installationen gedacht. Ein Image-Update verschiebt keine Daten.

!!! warning "Bisherige Pfade und Versionen erhalten"
    Ersetze weder Compose-Datei noch `.env` pauschal. Behalte Projektnamen, Datenbankwerte, Profile, Hostpfade und Volumes bei. Ein anderes Projektverzeichnis ändert die Bedeutung von `./data`. Bei der bisherigen Variante ohne Agent verwendest du weiterhin `-f docker-compose.no-agent.yaml`. Ältere Tags sind nicht automatisch unter den neuen Image-Namen verfügbar. Bewahre die vollständigen bisherigen Image-Referenzen für das Rollback auf.

Wenn du das statische Teams-Relay direkt aus dem Repository startest, liegen die Vorlagen jetzt unter `apps/matoloop-relay/`. Sie behalten den bisherigen Standardprojektnamen `matoloop-teams-relay`, damit das vorhandene `spool`-Volume eingebunden bleibt. Verwende bei einem abweichenden Projektnamen weiterhin denselben Namen und dieselbe `.env`.

## Update durchführen

Das Backend übernimmt beim Update ältere Chat-Metadaten einmalig. Nachrichten und bereits übermittelte Inhalte bleiben erhalten. Bei alten Skill-Dateikopien oder nicht eindeutig zuordenbaren MCP-Tools musst du den Skill gegebenenfalls neu laden oder das Tool erneut suchen. Ein Rollback aktiviert solche alten Zuordnungen nicht automatisch wieder.

Öffne im Benutzermenü unten links **Changelog**:

- **Seit dem letzten Update** zeigt die Release Notes zwischen der vorher installierten und der jetzt installierten Version. MatoLoop merkt sich diese Stände ab dem ersten Start mit dieser Funktion. Bis zum nächsten Update gibt es deshalb noch keinen Vergleich.
- **Noch nicht installiert** zeigt, was seit der jetzt installierten Version hinzugekommen ist. Vergleichsziel ist standardmäßig `develop`; du kannst auch die neueste offizielle Veröffentlichung wählen, sobald es eine gibt.

Die Ansicht lädt Release Notes von GitHub und installiert kein Update. Bei unbekannten oder lokal veränderten Builds ist kein genauer Vergleich möglich.

1. Prüfe den [Changelog](changelog.md) und die unten aufgeführten Upgrade-Hinweise für deinen Ausgangsstand.
2. Erstelle und prüfe eine [gemeinsame Sicherung](betrieb-und-datensicherung.md#zu-sichernde-daten) von Datenbank, Backenddateien, Schlüsseln, Agent- und Relay-Daten und Konfiguration. Probe die Wiederherstellung isoliert.
3. Wähle einen veröffentlichten festen `YYYY-MM-DD-<SHA8>`-Tag für alle MatoLoop-Images. Bei den `deploy/`-Vorlagen setzt du `MATOLOOP_VERSION` in der jeweiligen `.env`. Im Serverprojekt gilt der Wert auch für den mitgelieferten Agenten. Bei älteren Vorlagen ändere nur die Tags der verwendeten Imagevariablen, etwa `MATO_LOOP_IMAGE` und `MATOLOOP_AGENT_IMAGE`. Behalte bestehende Namen wie `mato-loop` oder `matoloop-teams-relay` bei, sofern der Zieltag dort veröffentlicht ist.
4. Prüfe die aktiven Dienste. Lade die Images und erstelle die Container im bestehenden Arcane-Projekt oder mit Compose neu. Beginne beim Server:

    ```bash
    docker compose config --quiet
    docker compose config --services
    docker compose pull
    docker compose up -d
    docker compose ps
    docker compose logs --tail=100 mato-loop
    ```

5. Prüfe `/api/health`, Anmeldung, bestehende Provider-Zugangsdaten, Sessiondateien und Versionen sowie Memory. Aktualisiere separate Agent- und Relay-Stacks im jeweiligen Projekt auf denselben Stand. Verwende dort für die Logs den jeweiligen Dienstnamen statt `mato-loop`. Prüfe die gemeldete Agent-Version, die Verbindung, `/health` beim Relay und die verwendeten Integrationen.

Beim Backendstart laufen Datenmigrationen automatisch. `develop` und `latest` sind veränderliche Tags, keine reproduzierbaren Update- oder Rollbackziele. CI veröffentlicht Images, aktualisiert aber deinen Server nicht.

### Weboberfläche neu laden

Bleibt ein alter Git-Auftrag nach dem Update als **Nicht gesendet** stehen, hole ihn zurück, prüfe Computer und Arbeitsordner und sende ihn neu. MatoLoop führt ihn nicht automatisch in einer anderen Arbeitskopie aus.

Beim Verbinden und nach einem Serverneustart erfahren Browser, installierte Web-App und Desktop-App, welche Version für sie vorgesehen ist. Hat sich das Ziel geändert, prüfen sie es direkt, ohne auf den nächsten regelmäßigen Check zu warten. Ein reines Backend-Update erfordert kein Neuladen und kein Desktop-Update.

Browser und Web-App prüfen zusätzlich bei der Rückkehr ins Fenster und stündlich bei sichtbarem Fenster. Die Meldung erscheint, sobald die neue Weboberfläche bereitsteht.

Bei **Update für MatoLoop Web verfügbar** übernimmst du die bereitstehende Weboberfläche mit **Jetzt neu laden**. Das aktualisiert nicht den Server.

Die Desktop-App enthält ihre eigene Oberfläche. Sie prüft nach der Anmeldung und danach alle 15 Minuten auf Updates. Sie prüft auch, wenn dein Computer aufwacht oder die App wieder online ist. Dafür musst du die App nicht neu starten.

Bei **Update für MatoLoop Desktop verfügbar** wählst du **Jetzt aktualisieren**. Die App bereitet das Update im Hintergrund vor. Speichere deine Arbeit und wähle **Jetzt neu starten**, um es zu installieren. Normales Beenden installiert nichts.

Bei einer [Setup-Installation](computer-und-terminal.md#desktop-und-agent-gemeinsam-einrichten) verwendet die App die gewählte Quelle. Unter Linux und macOS kann sie das Update direkt auf deinem Rechner bauen. Wenn du bei **Automatisch** den lokalen Build erlaubst, gilt das auch für spätere Updates, sobald das Setup zum ersten Mal lokal baut. Das kann einige Minuten dauern. Ein Terminal brauchst du dafür nicht.

Bei separat installiertem macOS-Desktop, DEB-Paketen oder wenn der integrierte Updater nicht verfügbar ist, führt **Download öffnen** zum passenden Paket auf GitHub. Installiere es dann manuell. Die Pakete haben noch keine bestätigte Herausgebersignatur. Installiere kein Paket, wenn seine Prüfsumme abweicht.

In beiden Fällen verschiebt **Später** die Meldung um eine Stunde. Wenn du angemeldet bist und beide Versionen eindeutig bekannt sind, zeigt **Was ist neu?** den Changelog vorab. **Neuerungen nach dem Update anzeigen** öffnet ihn zusätzlich einmal nach dem Versionswechsel für dasselbe Konto. Entferne das Häkchen, wenn du das nicht möchtest. Dafür muss der lokale Speicher verfügbar sein. Auf dem Desktop gilt die Auswahl sieben Tage für genau den angebotenen Stand.

## Computer-Agents aktualisieren

Der integrierte Computer wird ausschließlich über das Image des mitgelieferten Containers aktualisiert. Die folgenden Schritte gelten für eigene Computer.

Aktualisiere einen Agent, wenn seine Version vom vorgesehenen Agent-Stand abweicht. Die Versionsnummern von Server und Agent können unterschiedlich sein, obwohl beide aktuell sind. Bei fehlenden Funktionen weist dich MatoLoop auf das nötige Update hin.

Öffne **Einstellungen > Computer > Geräte > Verwalten > Aktionen > Agent aktualisieren**. **Agents aktualisieren (N)** neben **Computer hinzufügen** startet mehrere verbundene, updatefähige Computer nach einer gemeinsamen Bestätigung. Eine gemeinsame Meldung zeigt den Fortschritt und fasst die bestätigten Ergebnisse zusammen. Erwartete Verbindungsfehler der betroffenen Computer erscheinen währenddessen nicht als separate rote Meldungen. Details findest du im Wartungsstatus des jeweiligen Computers.

Die Aktualisierung verwendet den vom laufenden Backend festgelegten Agent-Commit, auch wenn dieser älter ist. Dirty- oder unbekannte Backendstände liefern kein verwaltetes Installationsziel. Lokale Checkouts bleiben ein ausdrücklicher Entwicklungsweg und werden nicht durch verwaltete Updates verändert.

Verwaltete native Agents wechseln beim nächsten Update mit dem neuen Installer vom Quellcode auf ein natives Paket. Bei älteren Installationen kann das erste Update noch den Installer über den Quellcode erneuern. [Übernimm eine separate Installation](computer-und-terminal.md#bestehende-installation-ubernehmen), statt sie vorher zu deinstallieren. Fehlt ein GitHub-Paket, etwa bei macOS auf `develop`, wähle `matoloop source local --agent`. Erst das nächste Update baut den Agent lokal. Mit `matoloop source auto --agent` kehrst du zur Automatik zurück. Ohne Zustimmung startet ein unbeaufsichtigtes Update keinen lokalen Build.

Für lokale Entwicklung deaktiviere automatische Updates am Gerät und führe das Setup im Checkout mit `--from-source` bzw. `-FromSource` unter Windows aus. Wiederhole das bei alten Entwicklungsinstallationen vor dem nächsten Update, falls sie noch als verwaltete Installation gespeichert sind.

Alternativ verwendest du bei separaten Docker-Agents `docker compose exec matoloop-agent matoloop-agent update`, bei nativen Agents `matoloop-agent update`. Ein Containerupdate überlebt Neustarts, aber die Neuerstellung des Containers stellt dessen Imageversion wieder her. Zugangsdaten und Workspaces bleiben in ihren Mounts.

!!! warning "Manuelle Updates unterbrechen Arbeit"
    Laufende MatoLoop-Aktionen auf dem Computer werden abgebrochen; Terminals, Browser und Browser-Setup werden geschlossen, auch aus anderen Chats. Ungespeicherte Eingaben können verloren gehen. Voraussetzungen und nötige sudo-Eingaben werden vorher geprüft. Bereits gestartete geschützte Dateischreibvorgänge dürfen abschließen; bei zu langer Wartezeit startet das Update nicht. Bei älteren Agents musst du laufende Vorgänge vorher selbst beenden.

Native Linux-Wartung kann eine geschützte sudo-Eingabe benötigen. Optional hinterlegst du unter **Computer > Geräte > Verwalten > Einstellungen > sudo-Passwort** ein eigenes Secret aus **Variablen & Secrets**. Die Zuordnung gewährt weder sudo-Rechte noch Aktionsfreigaben; das Konto benötigt diese Rechte bereits. Entfernen der Zuordnung oder Entkoppeln löscht das Secret nicht. Windows verwendet den installierten Wartungstask; Docker und passwortloses sudo benötigen kein hinterlegtes Passwort.

macOS verwendet die verwaltete Benutzerinstallation ohne sudo-Passwort. Der Agent ist nur während der Benutzeranmeldung verfügbar; beachte die [macOS-Einrichtung](computer-und-terminal.md#unter-macos-mit-apple-silicon-installieren).

Wartungsergebnisse werden lokal gespeichert und bei vorübergehender Nichterreichbarkeit später gemeldet. Ohne bestätigten Abschluss bleibt das Ergebnis unbekannt. Prüfe Wartungsstatus und gemeldete Version, statt aus einer Verbindungstrennung auf Erfolg zu schließen.

### Automatische Agent-Updates

**Administration > Computer > Agents automatisch aktualisieren** setzt den Instanzstandard; er ist anfangs ausgeschaltet. Pro eigenem Computer wählst du unter **Automatische Agent-Updates** **Instanzstandard**, **An** oder **Aus**.

Eine gemeinsame Meldung zeigt den Fortschritt der automatischen Updates. **Zu den Geräten** öffnet die Geräteliste mit dem Wartungsstatus pro Computer. Wenn du die Meldung schließt, laufen die Updates weiter.

Die Prüfung erfolgt beim Verbinden und nach Änderungen der Einstellung oder Secret-Zuordnung. Automatische Updates unterbrechen keine laufende Arbeit. Kann MatoLoop den Auftrag wegen einer unterbrochenen Verbindung nicht übermitteln, ist ein automatischer Wiederholungsversuch vorgesehen. Bei anderen Fehlern prüfe den Wartungsstatus und starte bei Bedarf ein manuelles Update.

## Hinweise für ältere Installationen

Diese Hinweise betreffen nur den Wechsel von den jeweils beschriebenen früheren Funktionen. Es sind keine zusätzlichen Schritte bei jedem Update. Prüfe nach dem Upgrade die wirksamen Rechte; ein Downgrade stellt entfernte Daten nicht automatisch wieder her.

### Gruppen nach dem Update prüfen

Beim ersten Update auf eine Version mit Gruppen kommen bisherige Administratoren in **Admin**, alle anderen Konten in **User**. Prüfe vor der nächsten Kontoanlage die [Gruppenrechte](betrieb-und-datensicherung.md#zugriffe-uber-gruppen-steuern): Auf einer eingerichteten Instanz übernimmt **User** die bisherigen Freigaben statt der Vorgaben für eine Neuinstallation.

Die Migration `0c0f3261fa97` übernimmt die bisherigen instanzweiten Freigaben für eigene Provider, Standardmodelle, Agentenprofile, Personas, Skills, Tool-Regeln, MCP-Server und Computer in die Gruppenrechte. Für Gruppen außer **Admin** gilt: Eine bisherige Sperre der Instanz oder der Gruppe hat Vorrang. **Eigene Sessionvorlagen** ist für bestehende Gruppen freigegeben, sofern die Instanz persönliche Vorlagen nicht gesperrt hatte. Ohne gespeicherte Vorgabe waren sie erlaubt. Persönliche Daten bleiben erhalten.

Waren eigene Computer gesperrt, bleibt zusätzlich der [technische Not-Aus](computer-und-terminal.md#computer-fur-die-instanz-freigeben) aktiv. Zum erneuten Freigeben musst du die Sperre aufheben und das Gruppenrecht prüfen.

**Vor einem Downgrade:** Ältere Versionen können persönliche Sessionvorlagen nicht je Gruppe sperren. Fehlt das Recht auch nur einer Gruppe außer **Admin**, deaktiviert das Zurücksetzen dieser Migration persönliche Vorlagen für alle Nicht-Administratoren. Ein Datenbank-Downgrade auf eine Version ohne Gruppen entfernt eigene Gruppen, ihre Einschränkungen und die Änderungshistorie.

### Agent-Protokoll auf v2 umstellen

Aktualisiere zuerst den Server. Nur in dieser Übergangsversion können sich ältere Agents (v1) noch für Updates verbinden. Bei **Update erforderlich** warte auf das konfigurierte automatische Update oder [aktualisiere den Agenten manuell](#computer-agents-aktualisieren). Andere Aktionen bleiben gesperrt.

Nutze für das Update und die erste Verbindung danach nur vertrauenswürdige Netzwerkwege. Bei bestehender Kopplung speichert der Agent den öffentlichen Signaturschlüssel einmalig mit der ersten gültig signierten Begrüßung (v2). Danach ist für diese Kopplung keine Rückkehr zu v1 möglich. [Sichere den neuen privaten Schlüssel](betrieb-und-datensicherung.md#zu-sichernde-daten) nach dem Umstieg.

### CarPlay auf Echtzeitgespräche umstellen

Aktualisiere Server und iPhone-App zusammen. [Aktiviere CarPlay erneut](anmeldung-und-oberflaeche.md#carplay-einrichten), auch wenn du bisher schon den Chatwechsel erlaubt hattest. Der bisherige Zugang gilt nicht für den erweiterten Sprachassistenten. Er erhält keine zusätzlichen Rechte durch das Update. Ohne erneute Aktivierung kannst du kein Gespräch über CarPlay starten.

### Ältere Sprachdaten

Die Migration `2825525631c0` entfernt die Tabelle `voice_items` mit den technischen Metadaten alter Sprachbeiträge. Deine Sessions, Chatnachrichten und gespeicherten Transkripte bleiben erhalten.

Für Sprachaufgaben bleibt die ursprüngliche Zuordnung (`source_session_id`) erhalten. Die Migration entfernt `work_session_id` auch dann, wenn die Spalte auf eine andere Session verweist. Ein Downgrade stellt weder diese abweichende Zuordnung noch die entfernten Metadaten wieder her.

### Modellwahl für Subagenten

Bei bestehenden Installationen heißt die bisherige globale Übernahme des Hauptmodells jetzt **Aktives Modell übernehmen**. Eigene Modellzuweisungen und die Vererbung der globalen Vorgabe bleiben erhalten. Soll Adaptive jeden Teilauftrag separat bewerten, wähle unter [Standardmodelle](provider-und-modelle.md#standardmodelle-und-sessionvorlagen) bei **Subagenten** die Option **Sessionmodell übernehmen** und speichere die Änderung.

### Arcane-Integration

Die Integration verwendet die API von Arcane 3.x. Aktualisiere einen Arcane-2.x-Manager und seine Agents vor dem Wechsel nach der [Arcane-Migrationsanleitung](https://getarcane.app/docs/get-started/migrate-v3.html). Prüfe danach die Verbindung und die erlaubten Umgebungen in MatoLoop.

### Schreibstil-Beispiele und mitgelieferte Skills

Entspricht deine persönliche Kopie nach dem Update vollständig dem ausgelieferten Standard, verwendet MatoLoop beim Backendstart wieder die Fassung der Instanz. Deine Wahl am Aktivierungsschalter bleibt erhalten. Ist die Zuordnung unklar, behält MatoLoop das persönliche Paket. Prüfe eine **Abweichende Fassung** bei Bedarf unter [Einstellungen > Agenten > Skills](skills.md#standard-skills-aktuell-halten).

Bekannte alte Standardanweisungen von **writing-style** werden beim Backendstart aktualisiert, auch in persönlichen Fassungen mit eigenen Beispielen. Die Beispiele wandern unverändert aus `SKILL.md` nach `references/writing-examples.md`; ID, Eigentümer und Aktivierungsstatus bleiben erhalten. Die Übernahme bereinigt bestehende Beispiele nicht nachträglich.

Hast du die Anweisungen selbst geändert oder existiert bereits eine gleichnamige Beispieldatei, bleibt die Fassung unverändert. Prüfe sie unter **Einstellungen > Agenten > Skills** beziehungsweise in der globalen Skill-Verwaltung und übernimm neue Regeln gezielt. Setze persönliche Pakete mit Beispielen nicht pauschal zurück: Zurücksetzen ersetzt das vollständige Paket und entfernt eigene Dateien. Sichere es vorher über **Paket herunterladen**.

### Freigaben und Profilzuordnungen

- Beim Wechsel zum gemeinsamen kategoriebasierten Freigabemodell werden vorhandene Freigaben zurückgesetzt; offene Agenten-Freigabeanfragen laufen ab. Bestätige benötigte Zugriffe erneut. Richtlinien, Presets und offene Memory-Vorschläge bleiben bei diesem Reset erhalten.
- Die Umstellung der Ordnernavigation setzt Navigationsfreigaben zurück. Wähle das Arbeitsverzeichnis ausdrücklich neu aus. Dieser separate Reset ändert keine Datei- oder Shell-Freigaben.
- Frühere Profilzuordnungen werden an Verbindungen übertragen, soweit sie denselben Eigentümerbereich betreffen. Bereits gespeicherte Verbindungsabweichungen gehen vor. Persönliche Zuordnungen zu globalen Verbindungen und veraltete Verweise werden entfernt; dadurch kann eine Verbindung verfügbar werden oder wegfallen. Downgrade stellt diese Zuordnungen nicht wieder her.
- Die Preset-Umstellung setzt gespeicherte Grundstandards auf privat **Komfortabel** und öffentlich **Ausgewogen**. Explizite Aktions- und Profilregeln bleiben erhalten. Vorhandene Dateisystem-Löschregeln werden für Session-Dateien übernommen, sofern dort keine eigene Regel besteht.
- Die getrennten Shell-Kategorien benötigen einen aktualisierten Agenten. Explizite Shell-Schreibregeln werden auch als Löschregeln übernommen, wenn keine eigene Löschregel besteht. Historische Freigaben werden nicht erweitert.

Für Persona- und Profiländerungen gibt es im Chat nur noch **MatoLoop persönlich anpassen** (`customize_matoloop`). Die Einstellungsseiten für Persona und Profil bleiben unverändert. Ausgeschaltete Tools **Persona ändern** und **Persönliches Profil ändern** werden in die gleichnamigen Richtlinien mit **Deaktiviert** für beide Modellbereiche übertragen. Dabei werden abweichende Richtlinien überschrieben; abgeleitete Profile behalten keine Ausnahme von einer geerbten Sperre. Prüfe nach dem Update die **Berechtigungen**: Die allgemeine Richtlinie **Persönliche Einstellungen ändern** gilt für diese beiden Änderungen nicht mehr. Ein Downgrade stellt die alten Schalter nicht wieder her; die übertragenen Sperren bleiben bestehen.

### MCP-Werkzeugnamen und Sperren

MCP-Werkzeuge erhalten lesbare Namen. Die Migration `c0d8c740723e` überträgt zuordenbare Deaktivierungen unter den alten technischen Namen auf die bestehenden Ressourcenregeln der jeweiligen Verbindung. Globale Sperren bleiben auch bei abweichenden Profilregeln gesperrt; Profilsperren werden einschließlich ihrer wirksamen Vererbung übernommen. Bei widersprüchlichen Ressourcenwerten bleibt die übertragene Sperre bestehen. Prüfe danach die **Berechtigungen** der betroffenen Verbindung und Profile.

Verbindungs-ID und ursprünglicher Werkzeugname bestimmen die Ressource; eine Umbenennung der Verbindung hebt ihre Sperren nicht auf. Historische Chat-Aufrufe bleiben unverändert. Nicht mehr zuordenbare alte Einstellungseinträge bleiben erhalten, sind aber keine Freigabe. Ein Downgrade behält die Ressourcenregeln und stellt die alten namensgebundenen Einstellungen nicht wieder her.

### Lokale MCP-Verbindungen (stdio)

Sichere wichtige Arbeit vor dem Update und aktualisiere das Backend und die betroffenen Computer-Agents gemeinsam. Die Datenmigration entfernt nur den gespeicherten Leerlauf-Timeout; bestehende Verbindungen und ihre Berechtigungen bleiben erhalten. Ein Downgrade stellt individuell gesetzte Timeout-Werte nicht wieder her.

### Browserrechte und alte Websiteprofile

Die Umstellung auf **Browser verwenden** und das zusätzliche Python-Recht verwirft bisherige Browserregeln und Browserfreigaben; offene Browseranfragen laufen ab. Danach gelten die neuen Profilstandards. Integrationsaktivierung und andere Rechte bleiben erhalten. Prüfe insbesondere automatische Browserrechte für Build.

Frühere dauerhafte Browserprofile werden weder geladen noch automatisch gelöscht. Behandle sie und ihre Backups vertraulich und bereinige nur ausdrücklich identifizierte Altbestände. Neue [Chat-Browserprofile](browser.md) sind davon getrennt und benötigen einen aktuellen Agent und ein aktuelles Backend.

### Modell-Ausgabelimits

Die einmalige Auto-Umstellung setzt bestehende Modell-Ausgabelimits auf **Auto**, auch ausdrücklich gewählte manuelle Werte. Es gibt keine interne Sicherung der alten Limits. Dokumentiere benötigte Obergrenzen vorher und setze sie nach dem Upgrade erneut. Ein Downgrade entfernt auch später eingetragene Limits, statt alte Werte wiederherzustellen. Kontext-, Reasoning- und andere Modellwerte bleiben bei dieser Migration erhalten.

### Websuche und Webabrufe

Persönliche SearXNG-Verbindungen und persönliche Suchanbieterwahl werden nicht mehr verwendet oder automatisch global übernommen. Jina-Verbindungen und die Anbieterwahl sind ebenfalls instanzweit. Alte Fallback-Werte werden ignoriert; der bisherige Primäranbieter bleibt erhalten. Richte benötigte Dienste als Administrator ein und prüfe die Auswahl unter **Tools > Einstellungen**.

Beim Wechsel zur alleinigen Tool-Konfiguration entfernt die Datenmigration alte Jina-/SearXNG-Verfügbarkeits- und Ladeabweichungen. Ausdrückliche Profilsperren werden als deaktiviertes `webfetch` beziehungsweise `web_search` in die Tool-Verfügbarkeit des Profils übernommen. Geerbte Sperren werden auch in abgeleiteten Profilen eingetragen, damit eigene Tool-Freigaben sie nicht aufheben. Das gilt konservativ auch für nicht ausgewählte Anbieterverbindungen und kann abgeleitete Profile stärker einschränken. Prüfe diese Tool-Einstellungen nach dem Update; die allgemeine Vorgabe „Integrationen nicht verfügbar“ wird nicht als Tool-Sperre übernommen. Ein Downgrade behält die übertragenen Tool-Sperren und stellt entfernte Anbieterabweichungen nicht wieder her.

### Windows-CLI nachrüsten

Führe bei alten Windows-Installationen den aktuellen Installationsbefehl aus **Einstellungen > Computer > Geräte** aus. Wird **Adopt an existing installation** vorgeschlagen, übernimm zuerst den bestehenden Agent. Starte das Setup danach erneut und wähle **Update**, falls die Version vom Serverstand abweicht. Deinstalliere oder bereinige vorher nichts: Kopplung und Workspace bleiben erhalten. Starte danach ein neues Terminal. Die CLI-Einrichtung erfolgt vor dem Versionswechsel und kann nach einem fehlgeschlagenen Update bestehen bleiben.

### Automationen und Aufnahmen

Ab Migration `5091955578b2` gilt eine Aktion für alle Auslöser. Hatte der Webhook eine andere Aktion als der manuelle Start, findest du ihn in einer zweiten, gleichnamigen Automation derselben Session. URL, Schlüssel und Filter bleiben gültig. Zeitpläne und bisherige Läufe bleiben beim Original. Prüfe bei Bedarf beide Einträge, bevor du sie umbenennst, pausierst oder löschst. Ein Downgrade führt sie nicht automatisch wieder zusammen. Vor einem Downgrade über `76795a92fb55` hinaus musst du **Nur benachrichtigen** und abweichende Überschneidungsregeln zurücksetzen. Prüfe dabei den Auftrag, damit kein Erinnerungstext als Agentenauftrag läuft.

Die Migration `1f5af26a8d74` entfernt die Auslöser **Agent hat geantwortet** und **Agent-Auftrag fehlgeschlagen**. Sichere bei Bedarf vorher die Zuordnungen. Noch eingereihte Läufe dieser beiden Auslöser werden abgebrochen, der Verlauf bleibt erhalten. Zeitpläne und Webhooks bleiben bestehen. Ohne sie startest du die Aufgabe künftig nur manuell. Bestehende Aufgaben verwenden **Nach Einschätzung des Agenten**. Ein Downgrade stellt entfernte Zuordnungen nicht wieder her; stelle vorher alle Benachrichtigungen auf den Standard zurück.

Früher verborgene Automationssessions bleiben mit IDs, Verlauf und Dateien als normale Chats erhalten. Alte Ausgabekopien bleiben historisch; neue Ergebnisse erscheinen nur in der Ausführungssession. Alte Konfigurations-/Lauflinks öffnen diese Session oder Nachricht. Ehemals archivierte Aufgaben werden deaktiviert; frühere Skillbindungen werden ausdrückliche Auftragsanweisungen.

Durch das frühere reine Transkriptionsverhalten verworfene Mikrofonaufnahmen werden nicht nachträglich wiederhergestellt. Alte Audio-Begleitdateien können noch von historischen Verweisen verwendet werden; lösche sie nicht pauschal. Aktuelle Audiokonvertierung arbeitet mit temporären Daten.

### Migration vom früheren Compose-Agenten

Ermittle das frühere Volume `<compose-projekt>_execution_agent_data` mit `docker volume ls`. Stoppe den alten Dienst und kopiere dessen vollständigen Inhalt mit Eigentümern und Rechten in den neuen Agent-Datenpfad. Prüfe insbesondere `agent-state/credential.json` (`0600`) und das private Elternverzeichnis (`0700`). Pairingzustand liegt im Credentialobjekt, nicht in `credential.pending.json`. Bei verlorenem Zugang entkopple und kopple erneut.

### Git-Aufträge mit vorherigem Commit

**Merge in Zielbranch** und **Pull Request erstellen** erlauben jetzt einen Aufgabencommit bei Bedarf ohne zusätzliches Häkchen. Prüfe die [aktuellen Git-Abläufe](git-und-worktrees.md#remote-einrichten-und-veroffentlichen), bevor du die Aktionen erneut startest. Der frühere führende Zusatz `--commit` bleibt für `/git-merge` und `/git-pr` lesbar, ist aber nicht mehr nötig. Bereits gesendete Auftrags-Prompts werden nicht nachträglich umgeschrieben.

### Entfernte Git-Integration {#removed-git-integration}

Vor dem ersten Neustart eines betroffenen alten Agents:

1. Stoppe ihn und entferne aus seiner Konfigurations-JSON ausschließlich die früheren Felder `gitExecutable` und `allowNetwork`, falls vorhanden. Auch `null` oder `false` sind keine gültigen Ersatzwerte.
2. Entferne ausschließlich `<config-parent>/git-home`, falls vorhanden, beispielsweise `MATOLOOP_AGENT_DATA/git-home`. Erhalte Elternverzeichnis, Zugang, Repositories, Workspaces und Verlauf.
3. Starte den neuen Agenten. Das Backend bereinigt alte Integrationssettings per Migration; lösche keine historischen Nachrichten, Tool-Ergebnisse oder Freigaben. Erhaltener Zugang braucht keine neue Kopplung.

Git bleibt als gewöhnlicher Shellbefehl auf dem verbundenen Computer verfügbar.

## Rollback

Für ein längerfristiges Rollback nutze eine stabile Version oder sichere die benötigten Images und nativen Pakete selbst. Von `develop` bleiben mindestens die letzten 20 Versionen und alle Veröffentlichungen der letzten sieben Tage verfügbar. Ein fester Tag allein garantiert bei älteren Entwicklungsständen keinen erneuten Download.

Verwende in jedem betroffenen Projekt die gesicherte Konfiguration mit den vorherigen vollständigen Image-Namen und festen Tags. Prüfe **vor dem Start**, ob der Datenstand mit den alten Images kompatibel ist. Lade die passenden Images und erstelle die Container erst mit einem kompatiblen Datenstand neu.

!!! danger "Ein Imagewechsel ist kein Schema-Rollback"
    Ältere Images können mit dem bereits migrierten Schema unvereinbar sein. Stelle dann die passende gemeinsame Sicherung von Datenbank, Backenddateien und Schlüsseln nach dem [isolierten Wiederherstellungsverfahren](betrieb-und-datensicherung.md#wiederherstellung-und-probe) wieder her. Ohne Sicherung sind verworfene Einstellungen und Freigaben nicht rekonstruierbar.
