# Computer verbinden und Terminal verwenden

Ein verbundener MatoLoop Agent ermöglicht Datei- und Shell-Zugriffe auf deinem Computer. Chat und Session-Ablage funktionieren auch ohne ihn. Plan und Build benötigen einen verbundenen Computer und einen zugänglichen Arbeitsordner.

## Computer einrichten

Ist der integrierte Computer freigeschaltet, wähle **MatoLoop** und deinen Arbeitsordner in der Session. Du brauchst weder eine Installation noch ein Kopplungstoken. Anzeigename und Zugriffsrichtlinien lassen sich ändern, die Installation verwaltet die Administration.

Beim ersten Start leitet MatoLoop den Linux-Namen aus deinem Benutzernamen ab. So bekommt `Viktor` das private Home `/home/viktor`. Ist der Name ungeeignet, reserviert oder schon vergeben, erhältst du einen Ersatznamen wie `mato10002`. Bestehende Linux-Namen und Home-Pfade bleiben unverändert. Im Terminal zeigt `echo "$HOME"` deinen Pfad an.

So verbindest du einen eigenen Computer, wenn die Instanz und deine Gruppe das erlauben:

1. Öffne **Einstellungen > Computer > Geräte > Computer hinzufügen**.
2. Wähle Plattform, Installationsweg und Zugriffsrichtlinien.
3. Prüfe die Backend-Adresse. Installiere und kopple den Agenten wie unten beschrieben über eine vertrauenswürdige Verbindung. Beim Koppeln speichert er den öffentlichen Schlüssel, mit dem er signierte Aufträge prüft. Du benötigst die Computer-ID und das einmalig sichtbare Token mit begrenzter Gültigkeit.
4. Wähle den verbundenen Computer und den [Arbeitsordner der Session](dateien-und-arbeitsordner.md#arbeitsordner-auswahlen).

Computer gehören deinem MatoLoop-Konto. Eine erneute Kopplung erfordert vorheriges Entkoppeln. Übersicht, Einstellungen und Wartungsaktionen öffnest du über den Computernamen oder das Zahnrad.

!!! warning "Der Agent hat Betriebssystemrechte"
    MatoLoop ist keine Betriebssystem-Sandbox. Begrenze Benutzerrechte, Mounts und Netzwerk passend zu deinem Einsatz. Direkte Aktionen in Computer-Dateien und im persönlichen Terminal verwenden deine Agent-Betriebssystemrechte, nicht die Tool-Rechte des Modells. Das Löschen eines MatoLoop-Kontos entfernt keine Computerdateien.

### Integrierten Computer zurücksetzen

Mit dem Zurücksetzen bekommst du ein frisches Linux-Konto auf deinem integrierten Computer. So kannst du auch von einem bisherigen Namen wie `mato10002` zu einem Namen wechseln, den MatoLoop aus deinem aktuellen Benutzernamen ableitet.

!!! warning "Sichere vorher deine Dateien"
    Der Reset beendet deine Prozesse und Terminals und löscht dein Linux-Konto, seine Gruppe und das gesamte Home-Verzeichnis unwiderruflich. Dazu gehören Arbeitskopien mit unveröffentlichten Änderungen, Schlüssel und Konfigurationen. Kopiere alles, was du behalten willst, vorher an einen anderen Ort. Dateien außerhalb des Homes werden nicht gelöscht und können mit der neuen Benutzer-ID unzugänglich sein.

1. Beende laufende und wartende KI-Aufträge auf diesem Computer.
2. Öffne unter **Einstellungen > Computer > Geräte** deinen integrierten Computer und wähle **Aktionen > Computer zurücksetzen**.
3. Gib `ZURÜCKSETZEN` ein und bestätige mit **Zurücksetzen**. MatoLoop richtet das neue Konto ein und koppelt es automatisch. Solange **Zurücksetzen ausstehend** angezeigt wird, ist der Vorgang noch nicht abgeschlossen.
4. Wähle die Arbeitsordner in deinen Sessions und Projekten neu. Alte Ordnerzuordnungen und computerbezogene Session-Freigaben werden entfernt.

Dein MatoLoop-Konto, deine Chats, die Session-Ablage und die Zuordnung zum Computer bleiben erhalten. Andere Benutzer und separate Computer sind nicht betroffen.

### Computer für die Instanz freigeben

Vergib in den [Gruppenrechten](betrieb-und-datensicherung.md#zugriffe-uber-gruppen-steuern) unter **Computer** unabhängig voneinander **Eigene Computer verbinden und nutzen** und **Integrierten Computer nutzen**. Eigene Computer umfassen auch separat betriebene Docker-Agents. Unter **Administration > Computer** steuerst du den Betrieb für die gesamte Instanz:

- **Integrierten Computer bereitstellen** (standardmäßig aus): Jedes aktive Konto mit dem passenden Gruppenrecht bekommt einen eigenen Computer im gemeinsamen Container. Ohne erreichbaren Launcher ist der Schalter gesperrt. Der gespeicherte Wert bleibt erhalten.
- **Leerlauf (Min.)** (standardmäßig 30): Bei Inaktivität endet nur der persönliche Agent-Prozess, nicht der Container. Mit `0` bleiben die Agenten aller berechtigten aktiven Konten dauerhaft gestartet. Bei einer Änderung gilt der neue Wert auch für bereits laufende Agenten.
- **Eigene Computer erlauben** (standardmäßig an): Bei aktivem Schalter gelten die Gruppenrechte. Wenn du das Ausschalten bestätigst, trennt MatoLoop bestehende Verbindungen zu eigenen Computern und sperrt neue Verbindungen und Kopplungen auch für **Admin**. Laufende Vorgänge können abbrechen und ungespeicherte Arbeit kann verloren gehen. Die Gruppenrechte und der integrierte Computer bleiben unverändert.

In der Computerauswahl bedeutet ein grünes Symbol „verbunden“ und ein graues „offline“. Ein orangefarbener Mond zeigt den Ruhezustand an, eine orangefarbene Sanduhr den Start.

Im **Ruhezustand** bleibt der Computer auswählbar. Wenn du eine Session mit diesem Computer öffnest, startet er automatisch. Das gilt auch für Automationen und den nächsten Zugriff nach einer Pause. Die erste Verbindung kann einige Sekunden dauern. Reine Statusabfragen starten den Computer nicht. Laufende Aufträge, Dateiübertragungen, Hintergrundprozesse, offene Terminals, Browser und laufende MCP-Server verhindern den automatischen Ruhezustand. Schließe ungenutzte Terminals und Browser, wenn der Computer schlafen soll.

Beende laufende Arbeiten vor dem manuellen Ausschalten. Die Computer der deaktivierten Art sind nicht mehr verfügbar. Registrierungen und Dateien bleiben erhalten. Bei integrierten Computern werden auch die Benutzerprozesse beendet.

!!! warning "Gemeinsames Netzwerk"
    Nur der Launcher benötigt erhöhte Rechte. Die Agenten laufen unter verschiedenen Linux-Benutzern ohne sudo. Das trennt private Dateien, aber nicht Netzwerk, Prozesssicht und Ressourcen. Andere Benutzer können Linux-Namen sehen und unter Umständen Dienste auf `localhost` erreichen. Nutze den Container nur für vertrauenswürdige Gruppen und sichere lokale Dienste ab.

### Separaten Docker-Agenten koppeln

Führe im Projektverzeichnis des separaten Stacks `docker compose exec matoloop-agent matoloop-agent pair` aus. Gib die im Einrichtungsdialog angezeigten Daten ein. Konfiguration und Zugang bleiben unter `/data`, Arbeitsdateien unter `/workspace`. Dieser eigenständige Container läuft als root mit deaktiviertem Docker-Seccomp. Begrenze Mounts und Netzwerkzugriffe.

### Desktop und Agent gemeinsam einrichten

Der Agent läuft unabhängig von der Desktop-App. Desktop benötigt eine HTTPS-Instanz ohne Pfad und unterstützt Linux x64, macOS mit Apple Silicon und Windows x64. Der Linux-Agent unterstützt zusätzlich ARM64.

Der kopierte Installationsbefehl aus **Computer hinzufügen** öffnet unter Linux, macOS und Windows das englischsprachige Setup. Verwende ihn nur für eine **vertrauenswürdige** Instanz.

1. Beende die Desktop-App vollständig, auf dem Mac mit **⌘Q**. Prüfe die erkannten Installationen. Wähle **Install** für neue Komponenten, **Update** zum Aktualisieren oder **Adopt an existing installation** für die [Übernahme](#bestehende-installation-ubernehmen). Das Menü zeigt nur passende Aktionen. Mit **0** beendest du das Setup.
2. Wähle **Desktop + Agent**, **Desktop** oder **Agent (Headless)**. Über SSH und bei erkannter Sitzung ohne grafische Oberfläche bietet das Setup nur den Agent an. Du kannst weiterhin interaktiv wählen, was du mit ihm machen möchtest. Mit `--desktop` oder `--all` wählst du auf unterstützten Systemen ausdrücklich auch die Desktop-App.
3. Prüfe Instanz, Komponenten und Quelle. Bestätige **Proceed? [y/N]** mit `y`. Die Eingabetaste allein bricht ab.
4. Auf dem Mac findest du die eingerichtete App in deinen Benutzerprogrammen. Öffne im Finder mit **⇧⌘G** den Ordner `~/Applications`. Das Setup bietet dir auch an, MatoLoop direkt zu starten.

**Up to date** bedeutet, dass die Version zur Instanz passt. **Differs from server** weist auf einen anderen Stand hin, nicht zwingend auf eine neuere Version. Unter **Installation details** findest du Versionsangaben und Pfade auch ohne Serververbindung.

Wenn du das Skript vor dem Start prüfen möchtest, lade es separat herunter. Unter Windows findest du es unter `/api/execution-agents/setup.ps1` auf deiner Instanz. Unter Linux und macOS ersetzt du im folgenden Beispiel die Adresse:

```sh
curl -fsS https://mato.example/api/execution-agents/install.sh -o install.sh
sh install.sh
```

Aus einem offiziellen MatoLoop-Checkout startest du `./scripts/install.sh` oder unter Windows `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\install.ps1`. Bestehende Agents bleiben im bisherigen Verzeichnis. Deinstalliere sie nicht vor dem Wechsel.

**Automatic** bevorzugt bei einer Neuinstallation das zum Serverstand passende GitHub-Paket. Fehlt es unter macOS oder Linux, kannst du dem lokalen Build für diese Komponente und spätere Updates zustimmen. Eine andere Quelle wählst du bei der Komponentenauswahl unter **Advanced options**. Bei fehlgeschlagener Prüfung bricht das Setup ab. Prüfsummen und die lokale Ad-hoc-Signatur auf dem Mac bestätigen nicht die Identität des Herausgebers.

Ein lokaler Build benötigt Git, auf dem Mac die Xcode Command Line Tools und für Desktop zusätzlich Node.js 22 mit npm, Corepack und Node-Headern. Unter Linux braucht der Agent-Build `objdump` aus `binutils`. Fehlendes `uv` wird unter Linux und macOS temporär bereitgestellt. Unter Windows baut das Setup nur den Agent lokal; dafür muss `uv` verfügbar sein. Der Windows-Desktop verwendet ein fertiges GitHub-Paket.

#### Ohne Rückfragen ausführen

Gib für das unbeaufsichtigte Setup die Komponente (`--agent`, `--desktop` oder `--all`) und `--yes` an. Bei einer Neuinstallation brauchst du außerdem `--instance-url`. Beispiel für einen Linux-Server mit heruntergeladenem `install.sh`:

```sh
sh install.sh install --agent --instance-url https://mato.example --yes
```

Fehlen Angaben oder Rechte, bricht das Setup ab. Unter Linux muss `sudo` ohne Rückfrage funktionieren. Unter Windows musst du die Aufgaben für den Agent zuerst interaktiv registrieren. Auf dem Mac benötigt der Agent eine aktive Benutzeranmeldung. Die Kopplung bleibt separat. Für einen lokalen Build ohne Rückfrage gib `--build-local` ausdrücklich an, falls die Quelle noch nicht gespeichert ist.

#### Bestehende Installation übernehmen

1. Prüfe mit `./scripts/install.sh status` im Checkout, welche Installationen das Setup erkennt. Unter Windows verwendest du stattdessen `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\install.ps1 status`.
2. Beende die Desktop-App und lass laufende Agent-Aufträge fertig werden. Ersetze `status` durch `adopt --agent`, `adopt --desktop --instance-url https://mato.example` oder `adopt --all`. Prüfe vorab die Instanzadresse. `install` ist kein Ersatz für die Übernahme.
3. Kontrolliere anschließend den Status. Unter Linux und macOS aktualisiert die Übernahme die ausgewählten Programme auf den passenden Serverstand. Der Agent startet dabei neu. Unter Windows übernimmt das Setup die vorhandene Version. Entwicklungsinstallationen verwaltest du weiter über den ursprünglichen Checkout.

Für **Desktop** gelten folgende Grenzen:

- **macOS:** Das Setup sucht `MatoLoop.app` in `~/Applications` und `/Applications`. Die App muss dir gehören und der Ordner beschreibbar sein. macOS kann erneut nach Berechtigungen fragen.
- **Linux:** Das Setup sucht AppImages in deinem Benutzerordner, in `~/Applications` und im lokalen Befehlsordner. Gib für andere Orte `--desktop-path` mit absolutem Pfad an. Bei einer umbenannten älteren Datei brauchst du zusätzlich `--desktop-revision` mit dem ursprünglichen vollständigen Commit. Ohne passende GitHub-Prüfsumme ist keine Übernahme möglich. DEB-Pakete bleiben in der Systemverwaltung.
- **Windows:** Nur registrierte Installationen für dein Benutzerkonto mit genau der zur Instanz passenden Version kommen infrage. Zur Prüfung muss 7-Zip bereits unter `Program Files` installiert sein.

Unter Linux und macOS bleibt die bisherige App mit der Endung `.before-matoloop` neben dem ursprünglichen Pfad als Sicherung erhalten. Prüfe die neue App, deine Anmeldung und eventuelle Verknüpfungen, bevor du die Sicherung selbst entfernst.

#### Quelle wählen und Komponenten verwalten

Öffne nach dem Setup ein neues Terminal und gib **`matoloop-agent`** ein. Das Menü funktioniert auch in der Windows-Eingabeaufforderung (CMD) und in PowerShell. `matoloop` bleibt als Kurzform verfügbar.

**Service** zeigt, ob der Dienst läuft. **Pairing** zeigt, ob lokal Zugangsdaten vorliegen, nicht ob der Server gerade erreichbar ist. Wähle **Pair agent** oder gib `matoloop-agent pair` ein. Die Serveradresse ist schon hinterlegt. Bei einem Fehler kannst du es erneut versuchen, ohne neu zu installieren.

Falls die Shell den Befehl noch nicht findet, verwende `~/.local/bin/matoloop-agent` unter Linux oder macOS, `"%LOCALAPPDATA%\MatoLoop\bin\matoloop-agent.cmd"` in CMD oder `& "$env:LOCALAPPDATA\MatoLoop\bin\matoloop-agent.cmd"` in PowerShell. Das Setup ergänzt bei Bedarf den Benutzer-Suchpfad, unter Linux und macOS über eine mit `# MatoLoop CLI` markierte Zeile im Shellprofil. Bei älteren Installationen verwende zuerst das [aktuelle Setup](#bestehende-installation-ubernehmen).

```sh
matoloop-agent status
matoloop-agent pair
matoloop-agent source
matoloop-agent source local --agent
matoloop-agent source github --desktop
matoloop-agent source auto --all
matoloop-agent update --desktop
matoloop-agent uninstall --agent
matoloop-agent uninstall --all
```

`source` zeigt die Einstellung an oder ändert sie offline für das nächste Update. Es startet weder einen Download noch einen Build oder Neustart. Ohne Komponentenauswahl gilt die Änderung für beide verwalteten Komponenten. Verwende unter Windows `local` nur mit `--agent`. Die Quelle schaltet automatische Updates weder ein noch aus. Beende die Desktop-App vor einem Update oder einer Deinstallation über die CLI.

Die Deinstallation erhält standardmäßig deine Einstellungen und Zugangsdaten. Im Menü kannst du die lokalen Agent-Daten einschließlich Kopplung ausdrücklich löschen. Auf der Kommandozeile löscht `--purge` die Daten der gewählten Komponenten, beim Desktop nur ein vom Setup angelegtes Profil unter Linux oder macOS. Vorhandene Profile und das Windows-Desktop-Profil bleiben bestehen. Bewahre eigene Dateien und Workspaces außerhalb der Installationsverzeichnisse auf. Die Deinstallation löscht keine externen Workspaces. Entferne eine heruntergeladene Skriptdatei nach Gebrauch selbst.

### Ohne Desktop-App installieren

Für einen einzelnen Agent nutze den Befehl aus den Computereinstellungen. Wähle **Install** und dann **Agent (Headless)**. Die Installation benötigt kein Electron oder Node.js. Die folgenden Pfade gelten für Neuinstallationen.

### Unter Linux installieren

1. Kopiere den Linux-Installationsbefehl aus den Computereinstellungen.
2. Führe ihn als normalen Benutzer aus. Für lokale Entwicklung kannst du stattdessen `./scripts/install-matoloop-agent.sh --from-source` im Checkout verwenden.
3. Bestätige nur die benötigten Systempakete und die Dienstverwaltung per sudo.
4. Schließe die Kopplung mit den Daten aus MatoLoop ab.

Die Installation verwaltet private Werkzeuge unter `~/.local/share/matoloop/agent`. Der systemd-Dienst startet beim Booten mit den Rechten des installierenden Benutzers. Browser-Setup ist optional; Terminal und OpenSCAD benötigen ihre jeweiligen Hostvoraussetzungen.

`matoloop-agent status` prüft den Dienst. `matoloop-agent pair` wiederholt eine fehlgeschlagene Kopplung, ohne neu zu installieren. `uninstall` erhält die Zugangsdaten; `uninstall --purge` entfernt die verwaltete Installation einschließlich Zugang. Workspaces bleiben in beiden Fällen erhalten.

### Unter macOS mit Apple Silicon installieren

1. Wähle **macOS (Apple Silicon)** in den Computereinstellungen und kopiere den Installationsbefehl.
2. Führe den Befehl im Terminal als normalen Benutzer aus, ohne sudo. Der Installer erkennt macOS automatisch; Intel-Macs und Rosetta werden nicht unterstützt. Homebrew ist nicht erforderlich.
3. Schließe die Kopplung mit Computer-ID und Token ab. Der Agent hat ein eigenes App-Paket, aber noch keine bestätigte Entwickleridentität. Nach Updates kann macOS erneut nach Berechtigungen fragen.

Die Installation verwaltet eigene Werkzeuge unter `~/Library/Application Support/MatoLoop/agent`. Updates folgen dem exakten Commit des laufenden Backends. Die Deinstallation erhält Workspaces; ohne `--purge` bleiben auch Zugangsdaten erhalten.

!!! warning "Nur während deiner Anmeldung aktiv"
    Der Benutzer-LaunchAgent startet bei der Anmeldung und endet bei der Abmeldung. Er ist kein Systemdienst für den Betrieb ohne angemeldeten Benutzer. Eine eigene App oder ein Tray-Symbol ist nicht erforderlich.

Dateien, Bash-Shell (`/bin/bash`) und interaktive Terminals verwenden POSIX-Pfade. Der Installer richtet die benötigte arm64-Version von ripgrep für die Dateisuche automatisch unter `tools/bin/rg` im Agent-Verzeichnis ein und prüft ihre feste SHA-256-Prüfsumme. Homebrew ist dafür nicht nötig. Browser-Unterstützung ist [optional einzurichten](browser.md#browser-einrichten). OpenSCAD wird nicht angeboten.

Mit sudo kannst du einzelne Shell-Befehle und unterstützte Dateiaktionen mit Administratorrechten ausführen lassen. Dein Konto benötigt dafür die passenden sudo-Rechte. Gib ein benötigtes Passwort nur über die geschützte Eingabe ein. Es ersetzt nicht die Freigabe der konkreten Aktion. Der Agent selbst läuft weiterhin unter deinem Benutzerkonto.

!!! warning "macOS-Datenschutz bleibt wirksam"
    TCC kann den Zugriff auf Schreibtisch, Dokumente, Downloads und andere geschützte Ordner verweigern. Eine MatoLoop-Freigabe ersetzt keine macOS-Berechtigung; der LaunchAgent kann andere Rechte haben als dein Terminal. Wähle einen zugänglichen Arbeitsordner oder prüfe die passenden Datenschutzrechte in den macOS-Systemeinstellungen. Umgehe die Schutzregeln nicht.

### Unter Windows installieren

1. Öffne eine normale Windows PowerShell unter dem Konto, das den Agenten besitzen soll.
2. Kopiere und starte den Windows-Installationsbefehl aus den Computereinstellungen.
3. Bestätige UAC für die Aufgabenregistrierung mit **demselben Windows-Konto**, nicht mit einem anderen Administratorkonto.
4. Gib das Kontopasswort, nicht die Windows-Hello-PIN, verdeckt im Terminal ein. Es wird dem Aufgabenplaner übergeben.
5. Kopple mit Computer-ID und Token.

Die Installation liegt unter `%LOCALAPPDATA%\MatoLoop\agent`, der Standardworkspace unter `%USERPROFILE%\mato-loop-agent\workspace`. Prüfe den Status mit `matoloop-agent status`. Der Starttask läuft unter dem Installationskonto ohne Anmeldung und ohne Administratorrechte.

PowerShell-Shellzugriff ist verfügbar. Die optionale [Browserfunktion](browser.md) richtest du anschließend über die Browser-Integration ein; OpenSCAD und interaktive Terminals werden unter Windows nicht angeboten. Zugangsdaten sind an den Windows-Benutzerkontext gebunden; beachte die [Datensicherung](betrieb-und-datensicherung.md#zu-sichernde-daten).

## Dateizugriff begrenzen

Jeder Computer besitzt getrennte Dateirichtlinien für Home und externe Pfade. Standardmäßig gilt im Home **Automatisch**, außerhalb **Nachfragen**. Sie steuern die ausdrückliche Ordnerwahl; **Nicht erlaubt** bleibt zusätzlich eine harte Grenze für Modellaktionen.

Dateiaktionen außerhalb des aktuellen Arbeitsordners benötigen außerdem die passende Profilberechtigung. Shell hat eigene Rechte ohne Workspace-Begrenzung. Zwei Schalter erlauben Shell-Aktionen in der Home- und externen Zone; beide sind anfangs aktiviert. Alle erkannten Zielzonen müssen erlaubt sein, bei unvollständiger Analyse auch die externe Zone. Einzelheiten stehen unter [Shell-Freigaben](freigaben-und-datenfreigabe.md#shell-aktionen).

### Temporäre Arbeitsdateien

Der eigene Session-Tempordner ist standardmäßig lesbar. **Agentenprofil > Temporären Arbeitsordner automatisch freigeben** ergänzt Schreibzugriff; Plan, Build und Sysadmin aktivieren ihn standardmäßig. Unter Linux liegt er unter `/tmp/mato-loop/<session-id>/`, unter Windows im entsprechenden Unterordner des Agent-Tempverzeichnisses.

Wenn der Agent eine Datei direkt in den eigenen Session-Tempordner kopiert oder schreibt, legt er den Ordner bei Bedarf mit der passenden Freigabe an. Das gilt nicht für weitere Unterordner.

Löschen und fremde Sessionordner benötigen normale Dateirechte. Computersperren, Toolverbote, sensible Zugriffe und Delegationsgrenzen gelten weiter. Ältere Agents ohne gemeldeten Tempbereich erhalten keine zusätzliche Freigabe. Plan verwendet diesen Bereich nur für Analyseprüfungen, nicht für Implementierung. Lege dort keine Secrets ab.

## Terminal öffnen

Öffne in einer gespeicherten Session mit verbundenem Computer **Control Center > Terminal**:

| Ansicht | Zweck |
| --- | --- |
| Agent-Ausgabe | Befehle des Agenten und gefilterte Liveausgabe sowie jüngste gespeicherte Ergebnisse |
| Terminal | Persönliche interaktive Shell im Home eines unterstützten Linux- oder macOS-Agents |

Klappe einen Shell-Aufruf im Chat auf, um dessen Befehl und gefilterte Liveausgabe direkt als schreibgeschützten Terminalblock zu sehen. Nach Abschluss bleibt das gespeicherte Ergebnis sichtbar. Neue Ausgabe scrollt mit, solange du nicht nach oben gescrollt hast. Beim erneuten Öffnen erscheinen die gespeicherten Standard- und Fehlerausgaben nacheinander, nicht zwingend in ihrer ursprünglichen zeitlichen Reihenfolge.

Enthält ein Abbruch- oder Fehlerergebnis keine gespeicherte Ausgabe, bleibt die bereits empfangene Liveausgabe vorerst sichtbar. Nach dem Neuladen oder Verlassen der Session lässt sie sich nicht wiederherstellen.

Deine eigenen Terminalbefehle laufen außerhalb der Modellrechte. **Strg+C** beendet den Vordergrundprozess deiner Shell; der Stoppknopf im Chat beendet den Agentenlauf. Das Schließen der Ansicht stoppt keinen Agentenbefehl. Abgeschlossene Wirkungen bleiben bestehen.

Neuladen, Zuklappen und Sessionwechsel erhalten die persönliche Shell. Der neueste berechtigte Viewer ersetzt den vorherigen. Tabentfernung, Shellende, Bindungsverlust oder Backend-/Agentneustart beenden sie. Persönliche Ausgabe ist nur ein begrenzter Arbeitsspeicherausschnitt; gespeicherte Agent-Ausgabe ist kein wiederhergestellter Prozess.

### Warum übernimmt der Agent mein `cd` nicht?

Jeder Agentenbefehl startet einen frischen Prozess im gewählten Sessionordner. Variablen, Aliase, Funktionen und `cd` werden weder zwischen Aufrufen noch aus deinem persönlichen Terminal übernommen. Wechsle den Session-Arbeitsordner ausdrücklich; zusammengehörige Shellschritte gehören in denselben Aufruf.

Unter Linux bleibt `HOME` das Benutzerverzeichnis des ausführenden Betriebssystemkontos, auch im Worktree und im persönlichen Terminal. `PWD` bezeichnet den Arbeitsordner. Programme können dadurch deine Benutzerkonfiguration verwenden, etwa die globale Git-Identität; im Container gilt das Benutzerverzeichnis des Containerkontos. Andere Host-Umgebungsvariablen werden nicht pauschal übernommen. Temporärdateien gehören weiterhin in den Session-Tempordner.

## Lange Agentenbefehle im Hintergrund ausführen

Klick links am laufenden Shell-Aufruf auf das Symbol mit dem gebogenen Pfeil (**In den Hintergrund**). Die Ausgabe muss dafür nicht aufgeklappt sein. Der Befehl läuft ohne Neustart weiter, und der Agent kann weiter auf Chatnachrichten reagieren. Klick auf seinen Chip neben **Aufgaben** und **Subagenten**, um die schreibgeschützte Live-Ausgabe ein- oder auszuklappen. Passen nicht alle Chips in die Leiste, wische auf dem Touchscreen seitlich oder scrolle mit dem Mausrad über der Leiste. Auf Geräten ohne Touchscreen kannst du auch die seitlichen Pfeile nutzen. Das quadratische Stopp-Symbol am Chip ist ohne Hover sichtbar und stoppt nach einer Rückfrage nur diesen Befehl. Nach Jobende verschwinden Chip und Panel; die Ausgabe bleibt am ursprünglichen Tool-Aufruf.

Die Kurzvorschau im Chip und in der Tool-Liste lässt einen vorangestellten `set -eu`-Befehl weg. In der aufgeklappten Terminal-Ausgabe siehst du den vollständigen Befehl.

Unter **Einstellungen → Computer** stellst du im Tab **Einstellungen** die Wartezeit im Vordergrund ein. Standardmäßig wechselt der Befehl nach 120 Sekunden in den Hintergrund. Auch ohne Automatik kannst du ihn manuell verschieben, und der Agent kann ihn direkt im Hintergrund starten. Das gilt auch für direkte Shell-Aufrufe im Chat mit geschützten Umgebungsvariablen, aber nicht für Aufrufe mit Administratorrechten, Toolskripte, Subagenten oder Automationen.

Die Wartezeit begrenzt nicht die Laufzeit. Ein im Aufruf gesetztes `timeout` gilt in Sekunden für den gesamten Befehl, auch nach dem Wechsel in den Hintergrund. Ohne `timeout` gilt bei diesen Befehlen nur ein ausdrücklich konfiguriertes Rechnerlimit – mit und ohne geschützte Umgebungsvariablen.

Ein Hinweis des Agenten, dass der Befehl im Hintergrund weiterläuft, bleibt auch ohne zusätzliche Schlussnachricht im Chat sichtbar. Sobald der Befehl endet, erhält der Agent das Ergebnis, sofern das aktuelle Profil und die Datenfreigabe das zulassen. Die Übergabe selbst erzeugt keine separate Meldung im Chat. Ein normales Antwortende lässt den Prozess weiterlaufen; der Stoppknopf eines laufenden Chats beendet auch Jobs dieses Laufs. Bei Verbindungsverlust kann der Status unbekannt bleiben. Der Befehl wird nicht automatisch neu gestartet.

## Aktualisieren oder Probleme beheben

Updates und ältere Installationsstände behandelt [Aktualisierung und Upgrade-Hinweise](aktualisierung.md#computer-agents-aktualisieren). Bei fehlenden Funktionen prüfe Computerstatus, gewählten Sessioncomputer, Profilrechte und die gemeldeten Operationen. Ein Verbindungsverlust löst keinen automatischen Computerwechsel oder erneute Ausführung aus.
