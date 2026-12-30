# Freigaben und Datenfreigabe

Eine Freigabe erlaubt bestimmte Aktionen für eine begrenzte Zeit und Ressource; sie überstimmt kein Verbot. Hier prüfst und widerrufst du einzelne Freigaben. Die allgemeinen Vorgaben änderst du unter [Tool-Rechte konfigurieren](tools-und-integrationen.md).

## Freigabeanfragen

Benötigt eine zulässige Aktion Zustimmung, pausiert der ausführende Agent. Die kompakte Freigabekarte zeigt die Aktion, das Ziel, gegebenenfalls die Begründung des Agenten und wesentliche Folgen. Unter **Freigabe für** steht die tatsächlich freigegebene Ressource; sie kann weiter reichen als das einzelne angezeigte Objekt. Über das Stiftsymbol bearbeitest du unterstützte Argumente. Normale Datei- und Ordnerfreigaben zeigen Pfad und Rechte statt einer Inhaltsvorschau; an konkrete Änderungen gebundene Bestätigungen behalten die nötigen Inhalte. Statt pauschaler Risikostufen zeigt die Karte die vorhandenen Aktionskategorien und konkrete Hinweise wie **Mit Administratorrechten** oder **Analyse unvollständig**. **Deaktiviert** und harte Grenzen sind dagegen keine durch Zustimmung überstimmbaren Rückfragen.

**Control Center > Benachrichtigungen** verweist auf den zugehörigen Chat; dort entscheidest du im Gesprächskontext. Für neue [Memory-Vorschläge](memory-und-dreaming.md#anderungsrichtlinien) ist das der **Assistent**, für ältere weiterhin die bisherige Quell-Session. Lesen oder Löschen eines Hinweises entscheidet nichts. Anfragen bleiben bei geschlossenem Browser offen, solange ihr Lauf aktiv ist. Ein Backend-Neustart beendet aktive Läufe und lässt deren Anfragen ablaufen; unabhängige Memory-Vorschläge bleiben erhalten.

## Entscheidungen

| Entscheidung | Wirkung |
| --- | --- |
| Ablehnen | Die angefragte Aktion wird nicht ausgeführt. |
| Einmal erlauben | Nur der angezeigte Aufruf mit den bestätigten Werten ist erlaubt, keine Wiederholung. |
| Für diesen Lauf erlauben | Passender angezeigter Zugriff gilt bis zum Ende des ausführenden Laufs. |
| Für Session erlauben | Passender Zugriff gilt auch für spätere Läufe derselben Session bis zum Widerruf. |

Bei normalem Lesen ist **Für diesen Lauf erlauben** vorausgewählt, sofern der Zugriff wiederverwendbar ist. Bei Schreiben, Löschen und vertraulichem Lesen ist **Einmal erlauben** vorausgewählt. Über den Pfeil am Button wählst du eine andere Gültigkeit. Prüfe danach **Freigabe für** und die angezeigten Rechte. Erst der Klick auf den Hauptbutton bestätigt die Auswahl.

Beispiel: Mit **Einmal erlauben** gibst du nur den angezeigten Paperless-Upload frei. Eine Schreibfreigabe für den Lauf kann dagegen auch weitere Uploads und Änderungen an anderen Dokumenten desselben Kontos erlauben.

Wenn du Argumente änderst, gilt die Freigabe nur für den geänderten Aufruf. Auch bei technisch nicht wiederverwendbaren Aktionen und bei **Vertrauliche Pfade und mögliche Secret-Ausgabe** auf **Nachfragen** steht für betroffene Aktionen nur die Einzelfreigabe zur Verfügung.

Reine Rechteanfragen heißen **Zugriff freigeben** beziehungsweise **Shell-Zugriff freigeben**. Sie erteilen die angezeigten Rechte für spätere Aktionen und führen jetzt keine Aktion aus.

Unter **Session > Freigaben** siehst du Kategorie, Computer und Ressource. Explizit erteilte Sessionrechte sind einzeln oder gemeinsam widerrufbar; abgeleitete Rechte bleiben davon unberührt. Laufrechte erscheinen dort nicht und bleiben von **Alle Session-Freigaben widerrufen** unberührt. Die Einträge sind keine offenen Anfragen und zählen nicht zum Benachrichtigungszähler. Reload beendet eine Freigabe nicht. Profil, Vertrauenslevel, Computer/Ressource, Kategorie und gegebenenfalls Integrationsrevision grenzen sie weiterhin ein. **Inaktiv** kennzeichnet eine nicht mehr passende Bindung, Computersperre oder einen nicht mehr unterstützten alten Freigabetyp. Ein Subagenten-Laufrecht überträgt sich nicht auf andere Läufe.

Abgeleitete Rechte für den [eigenen Session-Tempordner](computer-und-terminal.md#temporare-arbeitsdateien) änderst du am Profil, nicht mit einem Widerruf-Button. Eine Ordnerwahl erlaubt Navigation, keine Datei- oder Shell-Aktionen. Automatische Regeln und Shell-Präfixe gelten auch bei leerer Freigabeliste.

Ein reiner Modellwechsel oder eine andere Reasoning-Stufe löscht deine Session-Freigaben nicht. Sie gelten weiterhin nur für das passende Agentenprofil und Vertrauenslevel; ein Wechsel zwischen **Privat** und **Öffentlich** überträgt die Rechte nicht.

Neue Projekt-Sessions erhalten bei verfügbarem Modell automatisch eine widerrufbare Lesefreigabe für den Projektordner samt Unterordnern auf dem passenden ausgewählten Computer, wenn das wirksame Profil normales Dateilesen automatisch erlaubt und externe Pfade nicht verbietet. **Gelesene Projektdateien können dabei ohne weitere Rückfrage an das ausgewählte Modell übertragen werden.** Computergrenzen und vertrauliche Daten bleiben geschützt; Schreiben, Löschen und Shell erhalten keine zusätzlichen Rechte. Die Freigabe ändert weder Arbeitsordner noch Worktree. Du kannst sie unter **Session > Freigaben** widerrufen; sie wird nicht automatisch erneuert. Bestehende Sessions erhalten sie nicht nachträglich.

Eine Freigabe besteht aus **Zugriffsrecht, Ressourcenbereich und Laufzeit**. **Lesen und Schreiben** erlaubt auch normales Lesen desselben Bereichs, etwa zur Kontrolle einer Änderung. **Lesen**, **Löschen** und **Vertrauliche Daten lesen** bleiben ansonsten unabhängig. Diese Regel gilt für Dateien, Shell und Integrationen. Die effektiven Profil- und Integrationsregeln bleiben maßgeblich: Eine Freigabe erfüllt eine Nachfrage, überstimmt aber kein Verbot. Schon automatisch erlaubte Aktionen benötigen keine Zustimmung.

Neue Freigaben für einzelne Dateien gelten exakt für den angezeigten Pfad. Erkannte Ordner und neu anzulegende Ordner schließen Unterpfade ein. Kann der Pfadtyp nicht ermittelt werden, wird vorsichtshalber ein Bereich einschließlich Unterpfaden angefragt; reine Dateiaktionen wie Schreiben und Bearbeiten bleiben exakt. Die Liste nennt eingeschlossene Unterpfade im Klartext, ohne `/**` an den Pfad anzuhängen. Exakte Freigaben erlauben keine rekursiven Aktionen, wenn an der Stelle später ein Ordner liegt. Bestehende Freigaben behalten ihren bisherigen Umfang. Standardmäßig wird nur der angefragte Pfad freigegeben. Unter **Freigabe für** kannst du bei normalen Dateianfragen stattdessen den übergeordneten Ordner einschließlich Unterordnern auswählen. Die Auswahl nennt den vollständigen Pfad und ob Unterpfade eingeschlossen sind; sensible und Administratorzugriffe behalten ihre engeren Grenzen. Für gezielte Ordnerfreigaben kann der Agent über **Session-Freigaben anfragen** Lese-, Schreib- oder Löschzugriffe vorbereiten, ohne die vorgeschlagene Aktion auszuführen. Eine solche Freigabe wechselt nicht das Arbeitsverzeichnis. Geänderte Dateiinhalte allein heben sie nicht auf. Dateifreigaben erlauben keine Shell-Ausführung.

Eine neue Dateifreigabe ersetzt ältere Freigaben, wenn sie deren Rechte, Bereich und Laufzeit vollständig einschließt. Beispielsweise ersetzt **Lesen und Schreiben** für einen Ordner eine frühere Lesefreigabe für eine Datei darin. Andere Computer, Profile und Vertrauenslevel bleiben getrennt. Widerrufst du die umfassende Freigabe, werden die ersetzten Einzelrechte nicht wieder aktiv.

Die Workspace-Begrenzung hängt vom Agentenprofil ab: **Zugriff außerhalb des Arbeitsverzeichnisses** kann automatisch erlaubt, nachgefragt oder verboten werden. Plan und Build fragen außerhalb nach; Sysadmin hat standardmäßig keine Workspace-Begrenzung. Die jeweiligen Lese-, Schreib- und Löschregeln gelten trotzdem. Innerhalb des Arbeitsordners erlaubt Plan normale Datei-Leseaktionen und fragt bei Schreiben und Löschen nach; Build erlaubt Lesen, Schreiben und Löschen automatisch. Plan bleibt unabhängig von Freigaben auf Analyse und Planung beschränkt. Vertrauliche Daten behalten ihre eigene Prüfung.

Bei Integrationen gilt die Freigabe für die vom Adapter bezeichnete Ressource, zum Beispiel einen Kalender, ein Buch oder eine Rezeptsammlung, innerhalb derselben Verbindung. Weitere Aktionen der erlaubten Zugriffsarten können sie wiederverwenden; ihre jeweiligen Richtlinien werden trotzdem geprüft. Es gibt keine automatische Freigabe übergeordneter oder anderer Ressourcen.

Administrator-Dateizugriffe bleiben gesondert markiert und an den exakten Pfad gebunden. Einmalige Zurücksetzungen älterer Freigaben erklärt der [Upgrade-Guide](aktualisierung.md#freigaben-und-profilzuordnungen).

### Shell-Aktionen

Agentenbefehle laufen in frischen Prozessen im Sessionordner. Eine Shell-Freigabe prüfst du an der Anfrage; die persönliche Terminalzeile ist kein Freigabemechanismus. **Strg+C** im persönlichen Terminal betrifft dessen Prozess, der Stoppknopf im Chat den Agentenlauf. Einzelheiten zur Bedienung stehen unter [Computer und Terminal](computer-und-terminal.md#terminal-offnen).

Bei einer Lauf- oder Session-Freigabe für die Shell steht unter **Freigabe für** standardmäßig **Diesen Befehl**: Die Freigabe bindet den exakten Befehl an Computer, Arbeitsverzeichnis und Umgebung. Wiederholungen im gleichen Kontext sind innerhalb der gewählten Laufzeit abgedeckt; andere Befehle können erneut fragen. Für längere Aufgaben kannst du ausdrücklich **Shell auf diesem Computer** auswählen. Dann deckt die Freigabe weitere passende Befehle unabhängig vom Arbeitsordner ab. **Lesen und Schreiben** umfasst normale Lese- und Schreibbefehle; Löschen bleibt separat. Der Workspace ist der Startordner und keine Shell-Zugriffsgrenze. Die Profilregeln für Shell-Lesen, Shell-Schreiben und erkannte Shell-Löschaktionen bestimmen, ob automatisch ausgeführt, nachgefragt oder blockiert wird. Plan und Sysadmin fragen bei erkannten Schreib- und Löschaktionen nach; Build erlaubt alle drei Kategorien. Computerweite Sperren und die Prüfung vertraulicher Daten gelten weiterhin.

Gemischte Befehle benötigen alle betroffenen Kategorien: `touch neu.txt; rm alt.txt` benötigt Schreiben und Löschen. Erkannte Lösch- und Leerungsbefehle werden separat eingestuft; normales Schreiben oder Überschreiben bleibt Schreiben. Administratorbefehle und Befehle mit expliziten Umgebungswerten behalten ihre exakte Befehls-/Kontextbindung. Vorhandene optionale Präfixregeln ersetzen keine Löschfreigabe.

Unter Linux und macOS erkennt die Shell-Analyse auch typische Schreib- und Löschaktionen in direkt übergebenem Python- und Node.js-Code, beim Entpacken von Archiven und bei Dateiausgaben mit `awk`. Sie führt den Code zur Prüfung nicht aus und liest keine externen Skripte ein. **Lesen** bedeutet nur, dass keine Änderung erkannt wurde. Shell-Rechte sind keine Betriebssystem-Sandbox.

Das Modell soll angebotene Datei-Tools für unterstütztes Lesen, Suchen und Ändern verwenden; Shell dient unter anderem Builds, Tests, Git und Prozesssteuerung. Ein Toolwechsel darf keine verweigerte Aktion umgehen.

Unterstützt ein Computer-Agent eine benötigte Protokollfunktion noch nicht, erscheint ein allgemeiner Aktualisierungshinweis. Aktualisiere ihn über den vorhandenen Computer-Updateweg. Bis dahin bleibt die betroffene Funktion gesperrt, während kompatible Aktionen weiter nutzbar sind. Die getrennten Shell-Kategorien benötigen einen entsprechend aktualisierten Agenten.

## Vertrauenslevel und Datenfreigabe

- **Privat** bezeichnet einen von dir als vertrauenswürdig eingestuften Provider.
- **Öffentlich** behandelt ihn als externen Empfänger und verwendet die dafür konfigurierten Berechtigungen und Memory-Zielgruppen.

Unter **Administration > Provider > Einstellungen > Modelltrennung** aktivierst du die Unterscheidung privater und öffentlicher Modelle. Die Einstufung legst du pro Provider fest. Sie steuert die Tool-Rechte und bestimmt, welche Erinnerungen und persönlichen Profilangaben ein Modell neu abrufen darf. MatoLoop prüft dabei weder Standort noch TLS oder Betreiber. Auch unter **Administration > Allgemein > Grundeinstellungen** findest du einen Link zur Modelltrennung.

- Die Änderung wird sofort gespeichert.
- Ohne Trennung gelten für alle Modelle dieselben Datenfreigaben. Auch Cloud-Modelle können dann privat freigegebene Erinnerungen und Profilangaben erhalten.
- Die Auswahlfelder für die Trennung werden ausgeblendet; Berechtigungen verwenden den privaten Zweig unter **Alle Modelle**.
- Gespeicherte Einstufungen und öffentliche Regeln bleiben zum Wiedereinschalten erhalten.
- Laufende Läufe behalten ihre eingefrorene Einstufung.

Bei aktiver Modelltrennung findest du direkt unter dem Schalter diese Einstellungen. Schaltest du die Modelltrennung aus, werden sie ausgeblendet und bleiben gespeichert.

- **Wechsel von privaten zu öffentlichen Modellen**: Mit **Warnen** (Standard) bestätigst du den Wechsel einmal im Chat. **Erlauben** wechselt ohne Rückfrage. **Verhindern** blendet öffentliche Modelle aus und sperrt sie auch im Backend, sobald die Session oder das aktuelle Modell privat ist. Das gilt auch beim Profilwechsel. Zu einem privaten Modell kannst du immer ohne Warnung wechseln.
- **Vertrauensstufe der Session bei Modellwechsel**: **Nur auf privat umstellen** (Standard) stuft die Session beim Wechsel von einem öffentlichen zu einem privaten Modell als privat ein. Beim Rückwechsel bleibt sie privat. **Beibehalten** lässt die bisherige Einstufung unverändert. **An Modell anpassen** übernimmt die neue Stufe in beide Richtungen. **Beim Wechsel auf öffentlich wird damit auch der bisherige Verlauf für öffentliche Modelle in anderen Sessions auffindbar.**
- **Vertrauensstufe in den Session-Einstellungen ausblenden**: Verbirgt nur die manuelle Auswahl. Die automatische Einstufung bleibt aktiv.

Die automatische Anpassung greift nur, wenn du zwischen privat und öffentlich wechselst, auch über ein anderes Agentenprofil. Das Öffnen einer Session oder der Wechsel zwischen zwei gleich eingestuften Modellen ändert nichts. Hilfsmodelle, eigene Modellvorgaben von Automationen und Wiederholungen mit dem ursprünglichen Modell sind von den Wechselregeln ausgenommen.

### Was du mit der Modellwahl freigibst

!!! warning "Die Modelltrennung isoliert den Verlauf nicht"
    Die Modelltrennung ist ein Best-Effort-Schutz für neue Zugriffe. Sie trennt die Daten innerhalb einer Session nicht nach Modell.

    Wählst du ein Chatmodell oder wechselst du bewusst zu einem Agentenprofil mit eigenem Modell, kann dieses Modell ohne weitere Rückfrage den bisherigen Kontext **dieser Session** erhalten. Das gilt für jeden erlaubten Wechsel, auch zu einem öffentlichen Modell oder einem anderen Provider. Soll der neue Provider den Verlauf nicht erhalten, starte eine neue, leere Session.

Zum Verlauf gehören neben Nachrichten und Zusammenfassungen auch bereits übermittelte Tool-Ergebnisse (einschließlich Shell- und Subagenten-Ergebnissen), Dokumentauszüge, Bilder, eingeblendete Erinnerungen und Ausschnitte anderer Sessions. Frühere Angaben zu Profil, Tools, Computer, Repository-Regeln und Skills können ebenfalls enthalten sein. Kontext- und Medienlimits begrenzen, was das Modell tatsächlich erhält.

Auch dauerhaft gespeicherte Kontextnotizen, der Status offener Rückfragen und Freigabeanfragen sowie nach dem Wechsel eintreffende Shell-Ergebnisse dieser Session können für das neue Modell sichtbar sein. Der Wechsel erteilt keine zusätzlichen Zugriffsrechte. Geschützte Eingaben bleiben verborgen. Andere Sessions, private Erinnerungen und Profilfelder werden nicht neu zugänglich.

Subagenten arbeiten in eigenen Sessions. Der Hauptchat erhält ihre Ergebnisse und Rückfragen, nicht automatisch ihren gesamten Verlauf. Je nach [Modellvorgabe](provider-und-modelle.md#standardmodelle-und-sessionvorlagen) übernimmt ein Subagent das aktive Modell bei der nächsten Anweisung oder verwendet ein separat gewähltes Modell bis zum Auftragsende. Auch ein vom Hauptchat übernommenes Adaptive-Profil wählt für jeden neuen Teilauftrag separat. Ein neues Modell kann den bisherigen Subagentenverlauf einschließlich Bildern erhalten. Die Berechtigungsgrenzen bleiben bestehen.

**Mit der Wahl des Hauptmodells gibst du es auch als Ersatz für Subagenten frei.** Entfällt ihre eigene Vorgabe und greift keine andere, kann das Hauptmodell beim Folgeauftrag den bisherigen Subagentenverlauf erhalten. Das gilt auch beim Wechsel von einem privaten zu einem öffentlichen Modell.

**Ein Widerruf löscht keine bereits übermittelten Inhalte.** Entziehst du den Zugriff auf einen Computer oder Ordner oder deaktivierst du einen Skill, können frühere Pfade, Dateiauszüge, Repository-Regeln und Skilltexte im Verlauf bleiben. Sie erteilen keine Rechte und setzen aufgehobene Regeln nicht wieder in Kraft. Für neue Zugriffe gelten die aktuellen Rechte, auch wenn der Agent in derselben Session weitere Seiten eines geschützten Skill-Ergebnisses abruft.

Für einen privaten Verlauf wählt MatoLoop kein anderes, nicht freigegebenes öffentliches Chatmodell als Ersatz. **Hilfsmodelle** dürfen dagegen die für ihren eingestellten Zweck benötigten Daten ohne weitere Rückfrage verarbeiten. So kann auch ein öffentliches Modell für die Kontextkomprimierung privaten Verlauf erhalten. Prüfe deshalb auch deine [Standardmodelle](provider-und-modelle.md#standardmodelle-und-sessionvorlagen).

### Vertraulichkeit der Session festlegen

Unter **Session > Session-Einstellungen > Vertrauensstufe** stufst du den gesamten Verlauf als **Privat** oder **Öffentlich** ein. Beim ersten Senden übernimmt die Session die wirksame Einstufung des gewählten Modells, sofern du sie nicht vorher ausdrücklich gesetzt hast. Spätere Wechsel richten sich nach den [Einstellungen zur Modelltrennung](#vertrauenslevel-und-datenfreigabe). Die Einstufung teilt die Session nicht mit anderen Nutzern.

Private Modelle können eigene Sessions beider Einstufungen mit normalen Leserechten nutzen. Öffentliche Modelle erhalten automatisch nur öffentliche Sessions, einschließlich Titel und Vorschauen. Das gezielte Lesen einer anderen privaten Session oder eine Suche/Auflistung einschließlich privater Sessions benötigt **Vertrauliche Daten lesen**. Öffentliche Modelle sollen private Sessions nur auf ausdrückliche Nutzeranfrage einbeziehen. Die eigene aktuelle Session bleibt durch deine Modellwahl freigegeben.

Beim gezielten Lesen kann der freigegebene Ausschnitt auch gewöhnliche Tool-Ergebnisse und Dateiverweise enthalten. Die Freigabe für diese Session erlaubt weder die Suche in weiteren privaten Chats noch das Öffnen der genannten Dateien. Dafür gelten eigene Berechtigungen.

Neue Erinnerungen aus privaten Sessions sind beim Abruf nur für private Modelle sichtbar; öffentliche Sessions erzeugen für beide Modellbereiche sichtbare Erinnerungen. Bereits erzeugte Erinnerungen werden beim Umstellen nicht verändert. Eine manuelle Umstellung von **Privat → Öffentlich** verlangt eine Bestätigung. **Öffentlich → Privat** holt bereits übertragene Daten nicht zurück.

Wenn du die Session bewusst auf **Öffentlich** umstellst, kannst du auch bei aktiver Modellsperre ein öffentliches Chatmodell wählen. Das geht in der Oberfläche nur, wenn die Auswahlliste sichtbar ist.

Ohne Modelltrennung ist das Dropdown ausgeblendet und die Modellsperre unwirksam. Alle Modelle und Sessions gelten wirksam als privat; Session-Zugriffe nutzen normale Leserechte und neue Erinnerungen sind privat eingestuft. Gespeicherte Einstufungen und Schalterstellungen bleiben für das erneute Aktivieren erhalten.

### Pseudonymisierung prüfen

Für jede Übertragung gilt die Pseudonymisierung des aktuellen Zielmodells, auch für den Verlauf. Bereits als Platzhalter gespeicherte Angaben werden beim Wechsel nicht in Klartext zurückverwandelt.

Pseudonymisierung ist unabhängig vom Vertrauenslevel am Provider und optional am Modell einstellbar. Die ausdrückliche Auswahl **Öffentlich** schaltet sie im Formular zunächst ein; du kannst sie danach ausschalten. Die Auswahl **Privat** oder das Abschalten der Trennung ändert den gespeicherten Pseudonymisierungswert nicht. Sie erkennt bestimmte Kennungen und strukturierte Secrets, aber nicht beliebige vertrauliche Aussagen, Personen oder Orte. Bilder, Audio und andere Binärdaten werden nicht pseudonymisiert. Die Erkennung ersetzt keine bewusste Provider- und Datenwahl.

Der Telefonfilter schützt klar formatierte internationale Rufnummern mit `+` sowie Rufnummern in eindeutigen Telefonfeldern oder direkt hinter Beschriftungen wie `Telefon:` oder `Mobil:`. Unbeschriftete nationale oder ungewöhnlich formatierte Rufnummern können unerkannt bleiben. Nutze für solche Daten ein Modell, dem du die Originalwerte anvertrauen kannst.

## Rückfragen und geschützte Eingaben

Bei einer Rückfrage kannst du Antworten auswählen oder selbst eingeben. Mit **Fertig** kannst du auch dann abschließen, wenn noch Fragen offen sind. Deine Antworten erteilen keine Tool-Rechte.

- Navigiere in der Auswahl mit den Pfeiltasten. Mit `1` bis `9` wählst du eine nummerierte Antwort direkt. Bei Mehrfachauswahl schaltest du mit der Leertaste die fokussierte Antwort ein oder aus. `Enter` bestätigt die Auswahl und wechselt zur nächsten Frage oder sendet die Antworten bei der letzten Frage.
- Auf **Eigene Antwort** öffnest du das Textfeld mit `Enter` oder der Leertaste. Mit den Pfeiltasten kannst du auch einfach weiternavigieren. `Esc` bringt dich zur Auswahl zurück und behält deinen Text.
- Im Freitext fügt `Enter` einen Zeilenumbruch ein. `Strg` + `Enter` (Mac: `⌘` + `Enter`) geht auch aus einem Textfeld weiter oder sendet bei der letzten Frage.

Mit dem Augensymbol kannst du eine verdeckte Eingabe auf deinem Bildschirm anzeigen und wieder verbergen. Beim Fragenwechsel wird sie wieder verdeckt. Das Modell erhält nur eine Referenz, nicht den geschützten Wert. Auch ein eingegebenes oder gemerktes Administratorpasswort dient ausschließlich der Authentifizierung; Aktionen benötigen weiterhin passende Regeln oder Freigaben. Die Einzelheiten stehen unter [Variablen und Secrets](variablen-und-secrets.md).

## Memory und Personalisierung

Änderungen an Memory, Persona und persönlichem Profil können eine Freigabe benötigen. Prüfe Inhalt und privaten/öffentlichen Modellbereich, weil die Wirkung über diese Antwort hinausgeht. Memory-Vorschläge haben zusätzlich veraltete-Ziel-Prüfungen.

!!! warning "Keine Secrets in Prompts"
    Verwende geschützte Eingaben für Passwörter und Tokens. Normale Chat-, Persona- und Skilltexte können an Modelle übertragen werden; automatische Erkennung deckt nicht jede Darstellung ab.
