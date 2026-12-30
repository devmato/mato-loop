# Betrieb und Datensicherung

MatoLoop wird selbst gehostet. Die Produktionsvorlagen verwenden veröffentlichte Images; Entwicklung und Prüfungen verwenden dagegen `./scripts/dev.sh`. Die folgenden Betriebsbefehle gehören in das Verzeichnis deiner Produktionskonfiguration.

## Erstinstallation

Für eine neue Installation brauchst du Docker Engine und Compose v2 auf `linux/amd64`. Beginne mit dem Server. PostgreSQL ist dabei; Agent, lokale Embeddings und ein öffentliches Relay sind optional.

!!! warning "Nur für neue Installationen"
    Ersetze bei einem bestehenden Stack weder Projektverzeichnis noch Compose-Datei oder `.env`. Andere Bind-Pfade können eine leere Datenbank und neue Schlüssel erzeugen. Folge stattdessen der [Aktualisierung](aktualisierung.md).

1. Kopiere aus `deploy/matoloop` des gewählten [GitHub-Releases](https://github.com/devmato/mato-loop/releases) die `compose.yaml` und die `.env.example` als `.env` in das neue private Verzeichnis `/srv/stacks/matoloop`. Beschränke `.env` auf den Eigentümer (`0600`). Speichere weder `.env` noch `data/` in Git.
2. Setze `MATOLOOP_VERSION` auf einen tatsächlich veröffentlichten festen `YYYY-MM-DD-<SHA8>`-Tag statt des Platzhalters. Verwende denselben Tag für Server, Agent und Relay. Setze `POSTGRES_PASSWORD` vor dem ersten Start auf ein zufälliges langes Hex-Passwort. Es steht auch in der Datenbank-URL. Eine spätere Änderung in `.env` allein ändert das Datenbankpasswort nicht.
3. Setze `MATO_LOOP_PUBLIC_BASE_URL` auf deinen HTTPS-Ursprung ohne Pfad. **Administration > Allgemein > Grundeinstellungen** hat später Vorrang. Richte den [Reverse Proxy](#reverse-proxy-und-monitoring) ein: Der Server erwartet sichere Cookies und stellt HTTP zunächst nur lokal auf Port `10020` bereit. Für einen externen Proxy kannst du `MATO_LOOP_HOST_ADDRESS` auf eine private Adresse setzen und `MATO_LOOP_HOST_PORT` ändern. Beschränke den Zugriff auf den Proxy.
4. Wähle bei Bedarf die [Zusatzdienste](#zusatzdienste-auswahlen). Prüfe im Projektverzeichnis mit `docker compose config --quiet` und `docker compose config --services` die Konfiguration und die aktiven Dienste. In Arcane verwendest du pro Stack ein eigenes Projekt mit derselben Datei und denselben Umgebungswerten. Prüfe, dass `./data` auf dem Docker-Host im jeweiligen Projektverzeichnis liegt.
5. Starte das Projekt in Arcane oder mit Compose:

    ```bash
    docker compose pull
    docker compose up -d
    docker compose ps
    docker compose logs --tail=100 mato-loop
    ```

Öffne anschließend den konfigurierten HTTPS-Ursprung, lege das erste Administratorkonto an und folge dem [Schnellstart](schnellstart.md).

### Zusatzdienste auswählen

Setze im Serverprojekt in `.env` immer beide Werte passend zueinander. Ein Profil startet den Dienst, der zweite Wert steuert die Nutzung durch den Server.

| Zusätzlich zum Server und zur Datenbank | `COMPOSE_PROFILES` | `MATO_LOOP_EMBEDDING_ENABLED` |
| --- | --- | --- |
| Nichts | leer | `false` |
| Agent | `agent` | `false` |
| Lokale Embeddings | `embeddings` | `true` |
| Beides | `agent,embeddings` | `true` |

Infinity lädt beim ersten Start sein festgelegtes Modell. Das kann Minuten dauern. Die lexikalische Suche bleibt auch ohne Embeddings verfügbar. Stoppe vor dem Abschalten eines Profils den betreffenden Dienst noch mit aktivem Profil. Wende danach die geänderte Konfiguration erneut an.

### Separates Relay bereitstellen

Kopiere für ein neues verwaltetes Relay das Dateipaar aus `deploy/matoloop-relay` nach `/srv/stacks/matoloop-relay` und benenne `.env.example` in `.env` um. Setze `MATOLOOP_VERSION` wie beim Server und ersetze `MATO_RELAY_PUBLIC_URL=https://relay.example.com` durch deinen HTTPS-Ursprung. Teams-Variablen sind für den Start nicht nötig.

Das Relay schreibt über `MATO_RELAY_MANAGED_DIR=/data` in `./data`. Lege **vor dem ersten Start** das neue private Verzeichnis für UID/GID `10001:10001` an. Bei Benutzer-Namensräumen verwende die zugehörigen Host-IDs:

```bash
sudo install -d -m 0700 -o 10001 -g 10001 /srv/stacks/matoloop-relay/data
```

Starte den Stack im Relay-Verzeichnis. Leite HTTPS an den lokalen HTTP-Port `3978` weiter und prüfe `/health`. Für einen getrennten Proxy kannst du eine geschützte private Bindung mit `MATO_RELAY_HOST_ADDRESS` und `MATO_RELAY_HOST_PORT` festlegen. Schütze die Relay-Daten und protokolliere keine Zugangsdaten oder URL-Abfragen.

Kopple nur ein vertrauenswürdiges Relay: Es kann weitergeleitete Inhalte und Zugangsdaten einsehen.

1. Öffne in Arcane die interaktive Konsole des laufenden Relay-Containers und starte `matoloop-relay pair`. Alternativ führe auf dem Host im Relay-Verzeichnis `docker compose exec relay matoloop-relay pair` aus.
2. Lass die Konsole geöffnet. Der Einmalcode gilt **10 Minuten** und wird nach **5 Fehlversuchen**, beim Abbruch, beim Neustart oder durch einen neuen Code ungültig. Gib ihn nicht im Chat weiter und speichere ihn weder in `.env` noch in Protokollen.
3. Öffne **Administration > Kommunikation > Relay** in MatoLoop. Übernimm **Öffentliche Relay-URL** und **Einmalcode**, aktiviere die gewünschten Weiterleitungen und wähle **Relay koppeln**. **Code angenommen** heißt, dass das Relay für diese Instanz reserviert ist. Die Konsole meldet den Erfolg erst, wenn MatoLoop die Verbindung geprüft, die Konfiguration übertragen und die Kopplung gespeichert hat.
4. Mit `matoloop-relay status` siehst du die lokale Kopplung und die aktiven Funktionen. Für einen erneuten Verbindungstest wähle in MatoLoop **Testen und synchronisieren**.

Bleibt die Bestätigung aus, prüfe zuerst **Administration > Kommunikation > Relay**. Ist das Relay dort gekoppelt, wähle **Testen und synchronisieren**. Andernfalls wiederhole die Kopplung in derselben Instanz mit demselben Code. Nach der Codeannahme gibt auch ein Abbruch der Konsole das Relay nicht für andere Instanzen frei.

Trenne das Relay normalerweise in MatoLoop. **Nur zur Wiederherstellung**, wenn die bisherige Instanz oder der für die Wiederholung benötigte Code nicht mehr verfügbar ist, führe `matoloop-relay unpair` in der Container-Konsole aus und bestätige mit `TRENNEN`. Das Relay löscht seine Kopplung, Konfiguration und ausstehende Zustellungen. Die alte MatoLoop-Instanz wird dabei nicht geändert. Für eine neue Kopplung starte wieder `matoloop-relay pair`.

### Bestehende Produktionsvorlagen weiterverwenden

Behalte bei den bisherigen Vorlagen die vorhandene `.env` und prüfe insbesondere:

- `MATO_LOOP_IMAGE` (`matoloop-server`) und `MATOLOOP_AGENT_IMAGE` (`matoloop-agent`) mit demselben tatsächlich veröffentlichten festen `YYYY-MM-DD-<SHA8>`-Tag aus einem erfolgreichen Veröffentlichungsdurchlauf. Bestehende Stacks können `mato-loop` als Image-Namen beibehalten.
- Datenbankwerte, Hostpfade, Portbindung und HTTPS-Einstellungen. Behalte bei der bisherigen Variante ohne Agent bei allen Befehlen `docker compose -f docker-compose.no-agent.yaml` bei. Ein Umzug der Daten ist eine eigene Migration.

### Zugriffe über Gruppen steuern

Jedes Konto gehört genau einer Gruppe an. **Admin** ist geschützt und verwaltet die Instanz. **User** ist der veränderbare Standard für neue Konten, auch bei automatischer Kontoanlage über Microsoft 365. Bei einer Neuinstallation darf **User** globale Provider und Agentenprofile, eigene Personas und Sessionvorlagen sowie Projekte und Memory verwenden. Weitere Gruppenrechte sind zunächst aus.

1. Öffne **Administration > Benutzer & Zugriff > Gruppen**. Dupliziere über das Menü eine passende Gruppe oder wähle **Gruppe anlegen** für eine leere Gruppe. Duplizieren übernimmt weder Mitglieder noch Administratorrechte.
2. Öffne die gewünschten Bereiche. Gib für den Chat mindestens einen passenden Provider und ein Agentenprofil frei. **Alle, auch zukünftige** schließt später hinzugefügte Ressourcen ein. Schalte die Option aus, um einzelne Einträge auszuwählen. Eine leere Auswahl sperrt alle gemeinsamen Einträge dieses Bereichs.
3. Lege in der Gruppe fest, welche persönlichen Einstellungen die Mitglieder nutzen dürfen. Zum Beispiel erlaubt **Arbeitsbereich > Eigene Sessionvorlagen** eigene Vorlagen, ohne zusätzliche Profile oder Modelle freizugeben. Entziehst du ein Recht, bleiben die persönlichen Einstellungen gespeichert, wirken aber nicht mehr.
4. Wähle **Anlegen** oder **Speichern**. Öffne dann **Mitglieder** und suche unter **Mitglied hinzufügen** nach dem Konto. Um jemanden aus der Gruppe zu entfernen, wähle **Verschieben** und eine Zielgruppe.

Mit **Rechteübersicht öffnen** prüfst du die [gespeicherten Vorgaben je Agentenprofil](integrationen.md#rechte-und-profilverfugbarkeit), auch wenn die Gruppe noch keine Mitglieder hat.

Jeder Gruppenwechsel gilt sofort nach deiner Bestätigung. Du kannst die Gruppe auch unter **Administration > Benutzer & Zugriff > Benutzer** direkt am Konto wechseln. Vor dem Löschen einer eigenen Gruppe musst du alle Mitglieder neu zuordnen.

**Beispiel:** Dupliziere **User** für die Entwicklung und aktiviere unter **Computer** nur **Integrierten Computer nutzen**. Der Dienst muss zusätzlich unter [Administration > Computer](computer-und-terminal.md#computer-fur-die-instanz-freigeben) bereitstehen. Eigene Computer bleiben gesperrt.

Gruppenrechte ersetzen weder Instanzeinstellungen noch Profil- und Tool-Regeln. Sie teilen keine persönlichen Daten oder Computer. Entziehst du Computerrechte, können laufende Verbindungen abbrechen und ungespeicherte Änderungen verloren gehen. Der Web-Schalter betrifft die eingebauten Recherchewerkzeuge, keine Netzwerksperre für freigegebene Computer oder Integrationen.

### Anmeldung mit Microsoft 365 einrichten

Registriere MatoLoop im [Microsoft Entra Admin Center](https://entra.microsoft.com/) als **Web**-Anwendung. Trage als Umleitungs-URI exakt `<öffentlicher Ursprung>/api/auth/entra/callback` ein. Der in **Administration > Allgemein > Grundeinstellungen** gespeicherte öffentliche Ursprung hat Vorrang vor `MATO_LOOP_PUBLIC_BASE_URL`. Verwende die OpenID-Scopes `openid`, `profile` und `email`; MatoLoop benötigt für die Anmeldung keine Microsoft-Graph-Berechtigung. Erstelle ein Client Secret und hinterlege dessen **Wert**, nicht die Secret-ID.

1. Öffne **Administration > Benutzer & Zugriff > Anmeldeanbieter** und trage Verzeichnis-ID, Anwendungs-ID und Client-Secret-Wert ein. Speichere die Einstellungen zunächst ohne Aktivierung.
2. Wähle **Anmeldung testen** und melde dich bei Microsoft an. Der Test prüft nicht, ob dein MatoLoop-Konto verknüpft ist, und erstellt keine neue MatoLoop-Sitzung.
3. Aktiviere den Anbieter und speichere erneut. Verknüpfe dein bestehendes Konto über **Konto > Microsoft 365 verknüpfen**. Ein übereinstimmender Benutzername verknüpft keine Konten.

Mit **Neue Konten bei der ersten Anmeldung anlegen** erhalten noch nicht verknüpfte Microsoft-Identitäten automatisch ein normales MatoLoop-Konto. Das erstellt weder Administratorrechte noch ein lokales Passwort. Verwende dafür eine feste HTTPS-Adresse. Die lokale Anmeldung bleibt verfügbar; mindestens ein aktiver Administrator mit lokalem Passwort muss erhalten bleiben.

Wenn du die Verzeichnis-ID wechselst, funktionieren bestehende Verknüpfungen nicht mehr. Bei aktivierter automatischer Kontoanlage können stattdessen neue Konten entstehen. Plane die erneute Zuordnung der betroffenen Konten vor dem Wechsel.

Gruppenzuordnung und Kontosperren in MatoLoop bleiben unabhängig von Entra. Ein Entra-Login erstellt eine lokale MatoLoop-Sitzung; Entra-Sperren oder Abmeldungen beenden bestehende MatoLoop-Sitzungen nicht automatisch. Sperre bei Bedarf zusätzlich das Konto in **Administration > Benutzer & Zugriff > Benutzer**, um dessen Sitzungen zu widerrufen. MatoLoop speichert das Client Secret verschlüsselt; sichere den Credential-Schlüssel zusammen mit der Datenbank.

### Reverse Proxy und Monitoring

Veröffentliche MatoLoop am Ursprung ohne URL-Unterpfad. Der Proxy muss WebSocket-Upgrades und lang laufende Verbindungen unterstützen sowie SSE ohne Antwortpufferung weiterleiten. Stimme Timeouts und Uploadlimits mit deinem Einsatz ab. PostgreSQL und Infinity bleiben intern; die Produktionsvorlagen veröffentlichen deren Ports nicht.

- `/api/health/live` zeigt Prozess-Liveness.
- `/api/health` ist Readiness; Datenbank-/pgvector-Fehler ergeben HTTP 503.
- `embedding: "disabled"` ist bei ausgeschalteten Embeddings der erwartete Zustand.
- `embedding: "degraded"` bei sonst `status: "ok"` bedeutet fehlende Embeddings, nicht ausgefallenen Chat.

Überwache Containerstatus, Fehlerlogs, freien Speicher, Backup-Erfolg und Embedding-Degradation getrennt. Der Produktionsdienst heißt `mato-loop`, der Entwicklungsdienst `backend`. API-Zugangsdaten und OAuth-Callback-Querywerte gehören nicht in Proxylogs.

## App und Push-Benachrichtigungen

Ein Administrator richtet Web Push unter **Administration > Allgemein > Benachrichtigungen** mit einer überwachten Kontaktadresse ein. MatoLoop benötigt vertrauenswürdiges HTTPS und erzeugt `/data/secrets/web-push-vapid.pem`. Sichere diesen Schlüssel gemeinsam mit Datenbank und Backenddaten; Verlust macht bestehende Geräteabonnements unbrauchbar.

Installation und Aktivierung pro Gerät stehen unter [App und Push verwenden](anmeldung-und-oberflaeche.md#app-und-push-verwenden).

### Apple Push für die native iOS-App

Deine Instanz sendet direkt an Apple. Der Server braucht dafür nur ausgehenden HTTPS-Zugriff auf APNs. Ein Neustart ist nach dem Speichern nicht nötig.

1. Erstelle im [Apple-Developer-Konto](https://developer.apple.com/account/resources/authkeys/list) einen Schlüssel für den Apple Push Notification service (APNs). Sichere die `.p8`-Datei außerhalb von Git. Notiere die Key-ID und die Team-ID.
2. Öffne deine Instanz über HTTPS und wähle als Administrator **Administration > Allgemein > Benachrichtigungen > Apple Push für iOS > Apple Push einrichten**.
3. Wähle für einen über Xcode installierten Entwicklungsbuild **Sandbox (Entwicklung)**, für einen Produktionsbuild **Produktion**. Schlüssel und signierte App müssen zur Umgebung passen. Gib die Bundle-ID der Haupt-App und die Team-ID ein.
4. Wähle die `.p8`-Datei aus oder ziehe sie in das Dateifeld. Prüfe die aus `AuthKey_<Key-ID>.p8` übernommene Key-ID oder trage sie ein. Aktiviere **Apple Push aktivieren** und wähle **Speichern**. MatoLoop speichert den Schlüssel verschlüsselt und gibt ihn nicht wieder aus.
5. Melde dich mit demselben Administratorkonto in der iOS-App an, aktiviere **Push-Benachrichtigungen** im **Control Center > Benachrichtigungen** und erlaube Mitteilungen. Schicke die iOS-App in den Hintergrund, damit du das Banner sehen kannst. Wähle in der Weboberfläche **Status aktualisieren** und dann **Testbenachrichtigung senden**. Dieser manuelle Test umgeht die Push-Pause und prüft die Annahme bei Apple. Prüfe die Anzeige auf dem iPhone separat.

Unter **Apple Push bearbeiten** kannst du den Versand deaktivieren oder eine neue Schlüsseldatei hochladen. Ohne neue Datei bleibt der gespeicherte Schlüssel erhalten. Widerrufe den alten Schlüssel bei Apple erst nach einem erfolgreichen Wechsel, wenn ihn keine weitere App benötigt.

Aktualisiere Server und iOS-App gemeinsam. Die Erweiterung `MatoLoopNotification` braucht dieselbe App-Gruppe wie die App. Der APNs-Topic bleibt die Bundle-ID der Haupt-App. Teste die Vorschau mit einer echten Antwort: Die Testbenachrichtigung enthält keine Chatdaten oder Aktionen. Der Server verschlüsselt Text, Ziel und Aktionsdaten für das jeweilige Gerät. Apple erhält über APNs einen neutralen Hinweis, technische Kennungen einschließlich einer gerätespezifischen Gruppenkennung und gegebenenfalls den Ungelesen-Zähler. Erst auf dem Gerät wird die Vorschau entschlüsselt.

**Alternative für automatisierte Installationen:** Solange du nichts in der Weboberfläche gespeichert hast, liest das Backend `/data/secrets/apns.json` mit `enabled: true`, `environment` (`sandbox` oder `production`), `team_id`, `key_id` und `topic` (Bundle-ID) als JSON-Objekt. Lege den privaten Schlüssel als `/data/secrets/apns.p8` mit den Rechten `0600` oder `0400` nur für den Backend-Benutzer ab. Die Karte zeigt die Quelle an. Sobald du in der Weboberfläche speicherst, bleiben die Serverdateien unverändert, werden aber auch bei deaktivierter oder fehlerhafter Konfiguration nicht mehr verwendet.

## Optionalen Computer einrichten

Für den integrierten Computer starte das Profil `agent` und aktiviere unter [Administration > Computer](computer-und-terminal.md#computer-fur-die-instanz-freigeben) die Bereitstellung. Die Kopplung erfolgt automatisch. Sichere die persönlichen Homes einschließlich der Linux-Benutzerzuordnung gemeinsam mit der Datenbank. Das private Verzeichnis `/provisioning` enthält temporäre Kopplungsdaten und darf für Benutzer nicht zugänglich sein.

Für einen eigenen Computer verwende den separaten Stack aus `deploy/matoloop-agent`. Kopiere dessen `compose.yaml` und `.env.example` als `.env` nach `/srv/stacks/matoloop-agent`. Setze die Version des laufenden Servers und passe `MATOLOOP_AGENT_BACKEND_URL=wss://matoloop.example.com/api/execution-agents/connect` an. Starte diesen Stack im eigenen Verzeichnis und [kopple den Computer](computer-und-terminal.md#separaten-docker-agenten-koppeln). Speichere das Token nicht in `.env`.

## Zu sichernde Daten

Eine vollständige Wiederherstellung braucht einen gemeinsamen Stand von:

- PostgreSQL-Datenbank und Backend-`/data`, einschließlich Dateien/Versionen und `/data/secrets/credential.key`.
- Privatem Ed25519-Schlüssel des Backends unter `/data/secrets/signing.key`. Schütze die Datei und ihre Sicherung vor fremdem Zugriff. Stelle denselben Schlüssel wieder her, bevor du den Server startest. Bei unerwartetem Schlüsselwechsel kläre zuerst die Ursache. Ist der alte Schlüssel endgültig verloren, entkopple die betroffenen Computer und stoppe die Agents. Entferne im jeweiligen Agent-Datenverzeichnis nur `agent-state/credential.json` (unter Windows `agent-state/credential.dat`) und [kopple die Computer über eine vertrauenswürdige Verbindung neu](computer-und-terminal.md#computer-einrichten).
- `/data/secrets/web-push-vapid.pem`, falls Push eingerichtet ist.
- `/data/secrets/apns.json` und `/data/secrets/apns.p8`, falls du Apple Push über Serverdateien betreibst. Bei Einrichtung über die Weboberfläche brauchst du die Datenbank und die zugehörige `credential.key`. Schütze die Sicherung der Schlüssel.
- Agent-Konfiguration und vollständigem dauerhaften Datenverzeichnis sowie benötigten Home-/Workspaces.
- Vollständigem `data/` eines separat betriebenen Relays, einschließlich seiner vertraulichen Zugangsdaten.
- `.env`, gewählter Compose-Konfiguration, Proxykonfiguration und tatsächlich eingesetzten Image-Tags.

Wenn du `develop` nutzt, sichere auch die Images und nativen Installationspakete, die du zur Wiederherstellung benötigst. Ältere Entwicklungsstände werden [automatisch bereinigt](aktualisierung.md#rollback).

| Neuer Stack | Pfade im Projektverzeichnis |
| --- | --- |
| `matoloop` | `data/db` (PostgreSQL), `data/server` (Backend mit Schlüsseln), optional `data/agent/homes` einschließlich `.matoloop-uids.json` sowie der wiederherstellbare Cache `data/embedding-cache` |
| `matoloop-agent` | `data/state` und `data/workspace` |
| `matoloop-relay` | `data` (nur für den Relay-Benutzer) |

Provider-, OAuth- und persönliche Variable-Zugangsdaten liegen verschlüsselt in der Datenbank. Ohne passenden Fernet-Schlüssel sind sie nicht entschlüsselbar. Chat-Browserprofile liegen dagegen lokal im privaten Agent-Datenverzeichnis. Sie und ihre Sicherungen können sensible Website-Anmeldungen enthalten und gehören nicht in geteilte Backups.

Infinity-Modellcache und wegwerfbarer Agent-Sessioncache sind reproduzierbar. Agent-Zugangsdaten sind dagegen für eine Wiederherstellung ohne neue Kopplung erforderlich. Linux verwendet `<config-parent>/agent-state/credential.json` mit Dateimodus `0600` und eigentümergebundenem Verzeichnis `0700`. Windows verwendet DPAPI-gebundenes `agent-state/credential.dat`: eine Kopie ist ohne denselben entschlüsselbaren Windows-Benutzerkontext nicht portabel. Fehlt dieser Kontext, installiere die Tasks neu und kopple erneut.

### Konsistente Sicherung mit PostgreSQL-Dump

Dieses Beispiel gilt für `/srv/stacks/matoloop` und einen Backupordner außerhalb des Projekts. **Bei älteren Vorlagen** sichere stattdessen die tatsächlich verwendete Compose-Datei und alle bisherigen Hostpfade, etwa `/opt/mato-loop/data`, `/opt/matoloop-agent/data` und `/opt/matoloop-agent/home`. Übernimm die folgenden Pfade nicht ungeprüft.

Beende laufende Aufträge, schließe Browser und stoppe andere Prozesse, die in Workspaces schreiben. Stoppe separate Agent- und Relay-Stacks jeweils im eigenen Projekt und sichere dort `compose.yaml`, `.env` und das gesamte `data/` samt Eigentümern und Rechten in getrennten privaten Archiven. Lass den nächsten Befehl für `matoloop-agent` aus, wenn der Server keinen Agent betreibt.

```bash
umask 077
BACKUP_DIR="$HOME/matoloop-backups/$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p -m 700 "$BACKUP_DIR"
docker compose config --images > "$BACKUP_DIR/images.txt"
cp .env compose.yaml "$BACKUP_DIR/"
docker compose stop matoloop-agent  # nur bei aktivem Profil agent
docker compose stop mato-loop
docker compose exec -T db sh -c 'pg_dump --username="$POSTGRES_USER" --dbname="$POSTGRES_DB" --format=custom' > "$BACKUP_DIR/database.dump"
sudo tar --acls --xattrs --numeric-owner --anchored --exclude=data/db --exclude=data/embedding-cache \
  -cpf "$BACKUP_DIR/server-data.tar" data
```

Prüfe **jeden Befehl auf Erfolg**, bevor du den Backupstand als vollständig markierst. Sichere Proxy-/native Agentkonfigurationen zusätzlich. Die Datenbank bleibt für den logischen Dump aktiv, Backend- und Agent-Schreiber dagegen gestoppt. Ein laufendes PostgreSQL-Datenverzeichnis darf nicht als gewöhnliche Dateikopie dieses Dumps behandelt werden; eine physische Kopie erfordert einen vollständig gestoppten Datenbankdienst und kompatible PostgreSQL-Version.

Liste Dump/Archive zur Prüfung auf und starte danach den vorherigen Betrieb:

```bash
docker compose exec -T db pg_restore --list < "$BACKUP_DIR/database.dump"
sudo tar -tf "$BACKUP_DIR/server-data.tar"
docker compose up -d
```

Prüfe auch die separaten Archive und starte die zuvor aktiven separaten Dienste wieder. Archive und Konfiguration sind vertraulich und benötigen geschützte, möglichst getrennt gelagerte Kopien. Das erfolgreiche Auflisten ist noch kein Wiederherstellungstest.

### Wiederherstellung und Probe

Verwende einen frischen isolierten Zielhost bzw. leere geprüfte Zielverzeichnisse, mit gesperrten externen Integrations-/Agentverbindungen. Übernimm die gesicherten festen Image-Tags und die passende Compose-/`.env`-Konfiguration; veröffentliche den Dienst zunächst nicht. Passe Hostpfade bewusst an, ohne Browser-/Agent-Bindungsidentitäten stillschweigend umzuschreiben. Stelle mit gestopptem Backend/Agent die Dateien samt numerischen Eigentümern und Rechten wieder her, für die Standardpfade etwa:

```bash
# Im leeren Zielverzeichnis des Serverprojekts:
cp "$BACKUP_DIR/compose.yaml" "$BACKUP_DIR/.env" .
sudo tar --acls --xattrs --numeric-owner -xpf "$BACKUP_DIR/server-data.tar"
docker compose pull
docker compose up -d db
# Auf eine gesunde, leere Ziel-Datenbank warten: docker compose ps
docker compose exec -T db sh -c 'pg_restore --exit-on-error --no-owner --username="$POSTGRES_USER" --dbname="$POSTGRES_DB"' < "$BACKUP_DIR/database.dump"
docker compose up -d mato-loop
docker compose up -d embedding  # nur bei aktivem Profil embeddings
```

Stelle separate Agent- und Relay-Archive im jeweils eigenen leeren Projektverzeichnis wieder her. Prüfe insbesondere die Schreibrechte für UID/GID `10001:10001` beim Relay und verbinde nicht gleichzeitig eine Kopie und das Original mit der produktiven Instanz.

Prüfe vor externer Freigabe: Readiness, Anmeldung, Entschlüsselung eines bestehenden Providers, Sessiondateien und historische Versionen, Memory, persönliche Variablen, Automationsdefinitionen und deren Zeitpläne. Begrenze ausgehendes Netz auch beim Backendstart, damit wiederhergestellte Aufgaben keine echten externen Änderungen auslösen. Starte und prüfe den Agenten anschließend kontrolliert; prüfe Zugang, Betriebssystemrechte, Originalbindung, Browserzustand und Workspace. Nicht entschlüsselbare Windows-Zugänge erfordern neue Kopplung.

Erst nach der Probe stellst du Netzwerk und öffentliche URL wieder her und prüfst Integrationen und Push gezielt. Verpasste Automationstermine werden nicht rückwirkend ausgeführt. Dokumentiere Datum, Image-Tags und Prüfergebnis jeder Wiederherstellungsprobe. Dieser Ablauf ist eine Betriebsanleitung, kein Nachweis einer für deine Installation bereits ausgeführten Wiederherstellung.

## Entwicklungsdaten

Die Entwicklung verwendet im Gegensatz zu den neuen Produktionsvorlagen eigene Compose-Volumes je Arbeitskopie. `./scripts/dev.sh reset-storage` löscht die Instanzdaten einschließlich Datenbank, Konten, Secrets, Backenddateien, Kopplung und Agent-Arbeitsordner. Es ist keine normale Aufräumaktion. Gemeinsame Download-Caches bleiben erhalten.

## Aktualisierung

Verwende [MatoLoop aktualisieren](aktualisierung.md) für App- und Agent-Updates. Prüfe vor einem Update die dortigen Upgrade-Hinweise und erstelle eine gemeinsame Sicherung.

### Migration vom früheren Compose-Agenten

Siehe [Migration des Agent-Volumes](aktualisierung.md#migration-vom-fruheren-compose-agenten).

<a id="removed-git-integration"></a>

### Entfernte Git-Integration

Die erforderliche [gezielte Bereinigung](aktualisierung.md#removed-git-integration) steht im Upgrade-Guide. Entferne keine Repositories oder Zugangsdaten.

### Rollback

Folge dem [Rollback-Verfahren](aktualisierung.md#rollback). Ein bloßer Imagewechsel macht keine Datenmigration rückgängig.

Beim Löschen eines Benutzers entfernt MatoLoop dessen Datenbankdaten und Backend-Sessionbäume. Dateien, dauerhafter Agentzustand und bereits geschriebene externe Daten bleiben außerhalb dieser Löschung. Gemeinsame Instanzressourcen bleiben bestehen.
