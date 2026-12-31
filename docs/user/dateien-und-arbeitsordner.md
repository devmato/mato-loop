# Dateien und Arbeitsordner verwenden

Öffne **Control Center → Dateien**. Wähle am Anfang der Pfadleiste **Ablage** oder den Namen eines Computers. Beim Zurückwechseln siehst du wieder den zuletzt geöffneten Ordner. Der Computer und die Arbeitsordner des Chats ändern sich dabei nicht.

Im schmalen Control Center siehst du eine Liste. Wenn du es verbreiterst oder maximierst, wechselt die App bei genügend Platz zu großen Symbolen. Über **Listenansicht** und **Symbolansicht** wählst du selbst. Mit **Weitere Dateiaktionen → Ansicht automatisch wählen** stellst du die Automatik wieder her.

| Bereich | Zweck |
| --- | --- |
| Ablage → Sessions | Dateien und Versionen deiner eigenständigen Chats |
| Ablage → Projekte | Nach Projekt gruppierte Session-Ordner, keine zusätzlichen Projektdateien |
| Übrige Ablage | Dein persönlicher Speicher, integriert oder auf OneDrive |
| Computer | Gewöhnliche Pfade auf dem in **Dateien** ausgewählten Computer |

## Navigieren und auswählen

**Auf dem Touchscreen** öffnest du Dateien und Ordner mit einem Tipp. Halte einen Eintrag gedrückt, um seine Aktionen aufzurufen. Beim Zurückgehen bleibt der vorherige Ordner unmarkiert.

Für mehrere Einträge wähle **Weitere Dateiaktionen → Mehrfachauswahl** oder halte den ersten Eintrag gedrückt und wähle **Mehrfachauswahl**. Tippe auf die Einträge oder ihre Kästchen, um sie zu markieren oder abzuwählen. Unten findest du die **Aktionen** für die Auswahl. Mit **×** beendest du die Mehrfachauswahl.

**Mit Maus und Tastatur** markierst du einen Eintrag mit einem Klick und öffnest ihn mit Doppelklick oder `Enter`. Mit `Strg` (auf dem Mac `Cmd`) markierst du weitere Einträge, mit `Umschalt` einen Bereich. `Strg+A` markiert alle geladenen, sichtbaren Einträge. `Esc` oder ein Klick auf eine freie Stelle hebt die Auswahl auf.

Über den letzten Ordnernamen oder `Strg+L` gibst du einen absoluten Pfad ein. `Alt+←` und `Alt+→` blättern im Verlauf, `Alt+↑` öffnet den übergeordneten Ordner. Bei wenig Platz findest du den Verlauf und ausgelassene Ordner unter **…**. Mit `F2` benennst du einen Eintrag um. `Entf` fragt vor dem Löschen nach.

## Zwischen zwei Ordnern kopieren

1. Wähle **Geteilte Ansicht**. Bei wenig Platz findest du sie unter **Weitere Dateiaktionen**. Ziehe die Trennlinie, um die Bereiche zu vergrößern oder zu verkleinern.
2. Wähle auf jeder Seite Speicherort und Ordner. `Tab` wechselt in der Dateiliste die Seite.
3. Markiere die Dateien und drücke `F5`, um sie in den anderen Ordner zu kopieren. Alternativ nutze **Kopieren** und **Einfügen** über das Kontextmenü oder `Strg+C` und `Strg+V`.
4. Wähle **Geteilte Ansicht schließen** auf der Seite, die du behalten möchtest.

Ziehe die Auswahl auf einen Ordner, auch in der anderen Ansicht. Lass sie auf dem markierten Ordner los oder halte sie kurz darüber, bis er sich öffnet. So erreichst du auch tiefer liegende Ordner. Auf der freien Fläche legst du die Auswahl im aktuell geöffneten Ordner ab.

**Innerhalb desselben Computers, persönlichen Speichers oder Session-Ordners verschiebst du die Auswahl.** Halte beim Ziehen zum Kopieren `Strg` oder `Cmd` gedrückt. Zwischen verschiedenen Computern kopierst du immer. Zum Verschieben kannst du auch `F6` oder **Ausschneiden** und **Einfügen** wählen. Ziehst du Dateien vom Desktop in die App, lädst du sie hoch.

Fügst du eine Datei im selben Ordner ein oder ist der Name im Zielordner bereits belegt, erhält die Kopie einen freien Namen wie `Angebot - Kopie.pdf` oder `Angebot - Kopie (2).pdf`. Die vorhandene Datei bleibt unverändert. Beim Verschieben wird der Name nicht automatisch geändert.

Über Speichergrenzen hinweg kannst du nur einzelne Dateien kopieren, auch mehrere auf einmal. Ordner kannst du nur dort kopieren, wo der Speicher dies unterstützt. Bei einem Fehler stoppt die Übertragung. Bereits übertragene Dateien bleiben am Ziel. Kopien enthalten den gespeicherten Stand ohne Versionsverlauf und werden nicht synchronisiert.

### Große Dateien auf Computern kopieren

Wähle in beiden Bereichen denselben Computer oder zwei verschiedene Computer aus. Zum Kopieren brauchst du auf den beteiligten Computern aktuelle MatoLoop Agents. Du kannst auch Dateien über 1 GiB kopieren. Auf demselben Computer bleiben die Daten vor Ort. Zwischen zwei Computern leitet der Server die Daten in kleinen Blöcken weiter. Ein ausdrücklich gesetztes Größenlimit des Agents gilt weiterhin.

Der Kopierauftrag läuft weiter, wenn du den Chat wechselst oder den Browser schließt. Lass die beteiligten Computer und den Server eingeschaltet und verbunden. Öffnest du MatoLoop erneut, siehst du laufende Kopien wieder. Die Meldung zeigt bei längeren Kopien den Fortschritt und, soweit verfügbar, Geschwindigkeit und Restzeit.

Wähle **Abbrechen**, um den Auftrag zu stoppen. Warte auf die Rückmeldung des Computers. Ist die aktuelle Datei schon fertig, zählt sie als kopiert. Fertige Kopien bleiben erhalten. Das Schließen der Meldung blendet sie nur aus.

Bleibt das Ergebnis unklar, etwa nach einem Serverneustart oder Verbindungsabbruch, prüfe zuerst den Zielordner. Kopiere nur die fehlenden Dateien erneut.

## In mehreren Chats an einer Datei arbeiten

1. Öffne **Dateien** und wähle **Ablage**. Öffne die Speicherortauswahl erneut und wähle **Zum Stammordner (/)**.
2. Lege neben **Sessions** und **Projekte** einen eigenen Ordner an, etwa `Rechnungen`. Die beiden Systemordner verwaltet MatoLoop.
3. Öffne `Rechnungen` und wähle **Weitere Dateiaktionen → Als Arbeitsordner festlegen**. Der Agent verwendet diesen Ordner in diesem Chat für relative Ablagepfade. Bloßes Navigieren ändert ihn nicht.
4. Wähle in einem anderen Chat denselben Arbeitsordner oder nenne den vollständigen Pfad, etwa `/Rechnungen/Januar.pdf`.

Ohne Auswahl gilt der eigene Session-Ordner. Über **Zu dieser Session** gelangst du dorthin zurück und kannst ihn wieder als Arbeitsordner festlegen. Chat-Anhänge bleiben immer bei der Session. Die Wahl des Ordners ändert weder den Computer-Arbeitsordner noch die Zugriffsrechte des Agents. Du kannst andere eigene Chats in der Ablage öffnen, ohne den aktiven Chat zu wechseln. Der Agent kann Dateien anderer Chats nur im selben Projekt und mit entsprechenden Leserechten öffnen.

Wenn du einen Chat kopierst, übernimmt die Kopie einen Arbeitsordner innerhalb der Session nur, wenn der Ordner mitkopiert wurde. Ein persönlicher Arbeitsordner wird nicht übernommen. Wähle ihn in der Kopie erneut aus, wenn beide Chats an denselben Dateien arbeiten sollen.

## Persönlichen Speicher wechseln

Wähle in der **Ablage** unter **Weitere Dateiaktionen → Persönlicher Speicher** den **Integrierten Speicher** oder **OneDrive**. Für OneDrive brauchst du eine [Microsoft-365-Verbindung](integrationen.md) mit Dateizugriff. Wähle die Verbindung und gib einen vorhandenen, freigegebenen Ordner wie `/MatoLoop` an. Änderungen wirken direkt auf OneDrive. Verwende dort keine eigenen Einträge namens `Sessions` oder `Projekte` auf der obersten Ebene: Die Systemordner verdecken sie.

Die Auswahl gilt für alle deine Chats. Es werden keine Dateien übertragen. Wechsle zurück, um die bisherigen Dateien wieder anzuzeigen. Öffne Dateien im neuen Speicher neu und wähle dort gegebenenfalls den Arbeitsordner erneut. Bei einer OneDrive-Störung gibt es keinen automatischen Wechsel. Deine Session-Dateien und Versionen bleiben auf dem MatoLoop-Server verfügbar.

## Arbeitsordner auswählen

1. Wähle unter **Control Center > Session** den verbundenen Computer.
2. Öffne über das Ordnersymbol die Ordnerauswahl.
3. Wähle **Diesen Ordner auswählen**. Alternativ öffne in **Dateien** einen Ordner auf dem Computer der Session und wähle **Weitere Dateiaktionen → Als aktuellen Ordner verwenden**.

Das Suchsymbol rechts in der Ordnerauswahl öffnet ein Suchfeld in der Pfadleiste. Es filtert nur bereits geladene Ordner nach Namen, unabhängig von Groß- und Kleinschreibung; Unterordner werden nicht durchsucht. Über **Weitere Ordner laden** ergänzt du die Liste. Mit dem X oder `Esc` entfernst du den Filter und kehrst zur Pfadnavigation zurück.

Neue Sessions haben ohne ausdrückliche Auswahl oder Projektvorgabe keinen Arbeitsordner. Plan und Build benötigen einen zugänglichen Arbeitsordner. Unter Linux und macOS verwendest du absolute POSIX-Pfade, unter Windows etwa `C:/Users/Ada/workspace`. Beachte unter macOS zusätzlich die [Datenschutzrechte für geschützte Ordner](computer-und-terminal.md#unter-macos-mit-apple-silicon-installieren).

Beim Computerwechsel hat deine ausdrückliche Ordnerwahl Vorrang. Sonst verwendet MatoLoop zuerst den Arbeitsordner, den sich die Session für den Zielcomputer gemerkt hat, dann den bisherigen Pfad und zuletzt den Startordner für neue Sessions auf dem Zielcomputer. Jeder Ordner muss dort verfügbar und erlaubt sein. Ist keiner nutzbar, kannst du trotzdem wechseln. Für Plan und Build wählst du vor dem nächsten Lauf wieder einen Arbeitsordner.

Prüfe nach dem Wechsel den Arbeitsordner: [Git-Kurzbefehle](git-und-worktrees.md#arbeitsbereich-oder-branch-wechseln) verwenden die dortige Arbeitskopie. Auch bei gleichem Pfad auf beiden Computern werden keine Dateien oder lokalen Änderungen übertragen.

Eine Ordnerauswahl erlaubt Navigation im gewählten Baum, keine Datei- oder Shell-Aktionen. Diese unterliegen ihren eigenen [Rechten und Freigaben](freigaben-und-datenfreigabe.md). Computerwechsel des Modells benötigen ebenfalls passende Rechte. Bei Verbindungsverlust erfolgt kein automatischer Wechsel oder erneuter Versuch.

!!! warning "Keine Betriebssystem-Sandbox"
    Der Agent arbeitet mit den Rechten seines Betriebssystembenutzers. Deine direkten Aktionen in Computer-Dateien umgehen absichtlich Modellrichtlinien und können auf dessen erreichbare Pfade zugreifen. Eigentümer- und technische Linkprüfungen bleiben bestehen. Das Löschen deines MatoLoop-Kontos entfernt keine Computerdateien.

Für geschützte Computerdateien kann das Modell Lesen, Schreiben, Bearbeiten und Löschen mit Administratorrechten anfragen, wenn dein Agent dies unterstützt. Prüfe vor einer Löschfreigabe den Zielpfad und die Angabe **Rekursiv löschen**. Eine Passwortabfrage dient nur zur Anmeldung und ersetzt keine Aktionsfreigabe. Gelöschte Computerdateien haben keine MatoLoop-Wiederherstellung; eine rekursive Löschung kann bei einem Fehler oder Abbruch teilweise ausgeführt sein.

Native Linux-Dateioperationen folgen keinen symbolischen Links – auch nicht mit Administratorrechten. Das betrifft etwa viele Pfade unter `/sys/class`. Für solche Systemdiagnosen kann die Shell verwendet werden, sofern deren eigene Rechteprüfung den Zugriff erlaubt.

## Dateien hochladen und verwalten

In **Dateien** kannst du Ordner öffnen, filtern und durchsuchen, Dateien hoch- und herunterladen, anlegen, umbenennen oder löschen. Unter **Computer** kannst du auch direkt einen absoluten Pfad öffnen. **Ordner als ZIP herunterladen** ist für Session- und Computerordner verfügbar; große oder unsichere Dateibäume können abgelehnt werden.

Bis zu vier Dateien lassen sich gemeinsam auswählen und nacheinander hochladen. Für persönliche Dateien und Kopien in den oder aus dem persönlichen Speicher gilt eine Grenze von 64 MiB pro Datei, für normale Chat-Anhänge und Übertragungen zwischen Session-Ordner und Computer bis zu 1 GiB. Niedrigere Instanz-, Anbieter- und Speicherkontingente gelten weiterhin. Vorschau-, Format- und Mediengrenzen bleiben getrennt.

Mit **Zum Chat hinzufügen** übernimmst du eine gespeicherte Datei aus der Vorschau als Anhang in den aktuellen Entwurf. Die Nachricht wird nicht gesendet. Speichere Änderungen im Editor zuerst. Wenn du den Dateitab schließt, kehrst du zum Tab **Dateien** zurück, sofern du die Datei dort geöffnet hast und der Tab noch offen ist.

Beim Verschieben einer Session bleibt ihr vollständiger Dateiverlauf erhalten. Verweisen andere Sessions darauf, kann die besitzende Session nicht verschoben oder gelöscht werden.

## Text und Markdown bearbeiten

Öffne eine unterstützte Textdatei im Editor und speichere ausdrücklich. Markdown bietet Quelltext und eine bereinigte Vorschau, keinen WYSIWYG-Editor; externe Vorschau-Bilder bleiben deaktiviert. Für gespeichertes Markdown öffnet **Als PDF speichern** die Druckansicht deines Browsers. Ungespeicherte Änderungen werden nicht exportiert.

Tabs behalten Entwurf, Auswahl und Undo-Verlauf im Browser-Arbeitsspeicher. Tabwechsel und Zuklappen erhalten sie, ein Reload nicht. Bei einem Speicherkonflikt vergleichst du den Serverstand und entscheidest, welchen Stand du behältst; keine Auswahl speichert oder mischt automatisch.

Wenn du bei geöffneter Datei eine Nachricht sendest, erhält der Agent nur einen Dateiverweis und den Status ungespeicherter Änderungen, nicht automatisch den Inhalt. Solange der übermittelte Stand als ungespeichert markiert ist, werden passende Modell-Schreibzugriffe blockiert.

Markiere im Quelltext eine Stelle und wähle das Kommentarsymbol direkt an der Auswahl. Ist das Symbol nicht sichtbar, wähle **Weitere Editor-Aktionen (⋮) → Auswahl kommentieren**. Auf schmalen Bildschirmen öffnet sich ein Dialog. Beim Bestätigen erscheint eine Karte mit Datei, Zeilen und Ausschnitt im Chatentwurf. Sie wird erst mit der Nachricht gesendet. Mit **Nur im Editor speichern** oder durch Entfernen der Karte aus dem Entwurf bleibt der Kommentar nur im Editor.

Öffne einen vorhandenen Kommentar über die Markierung oder das Symbol neben der Zeile. Das Chat-Symbol mit Plus übernimmt ihn erneut in den Entwurf. Die Dateiangabe auf der Karte führt im selben Browser zurück zur Stelle. Ist die Stelle nach einer Dateiänderung nicht eindeutig zu finden, bleibt der Kommentar in der Liste **Dateikommentare**. Editor-Kommentare werden nur in diesem Browser gespeichert, nicht in der Datei oder in Git. Gesendete Karten bleiben unverändert.

!!! warning "Gleichzeitige Änderungen abstimmen"
    Agentenänderungen arbeiten gegen den Dateiinhalt bei der Tool-Ausführung, nicht gegen einen beim früheren Lesen festgehaltenen Gesamtstand. Vollständiges Schreiben kann vorhandene Inhalte ersetzen. Vermeide parallele Änderungen derselben Computerdatei und prüfe anschließend den Diff; interne Schreibsperren halten externe Programme nicht auf.

## Interaktive HTML-Dateien ansehen

Bitte den Agenten um eine interaktive Ansicht im Chat, etwa für einen Rechner oder ein filterbares Diagramm. Der Inhalt erscheint direkt im Chat. Über **Vorschau im Vollbild öffnen** bekommst du mehr Platz. Spätere Dateiänderungen ersetzen die veröffentlichte Version nicht. Für ein statisches Ablaufdiagramm genügt Mermaid.

Nur die Voreinstellung **Alles bestätigen** fragt vor dem Erstellen einer interaktiven Ansicht nach. Das gilt auch im Profil **Plan**. Abweichende Tool-Regeln und Schreibsperren gelten weiterhin.

Sichtbare interaktive Vorschauen in eigenen Chats starten standardmäßig automatisch. Unter **Administration → Allgemein → Grundeinstellungen** kann ein Admin **Vor interaktiven Inhalten im Chat warnen** einschalten. Dann wählst du **Starten** und bestätigst die Ausführung. Ob der Agent neue Ansichten erstellen kann, lässt sich separat unter **Administration → Tools → Verfügbarkeit** beim Tool **Interaktive Ansicht** einstellen.

Öffne normale HTML-Anhänge im Control Center und wechsle wie bei Markdown über **Vorschau anzeigen** und **Quelltext anzeigen** zwischen Vorschau und Quelltext. Das gilt auch für HTML unter **Dateien → Computer**. Im Editor zeigt die Vorschau deinen aktuellen Entwurf, ohne ihn zu speichern. **Vor HTML-Vorschau in Dateien warnen** ist standardmäßig an und lässt sich unabhängig von der Chat-Warnung unter **Grundeinstellungen** ändern.

!!! warning "JavaScript wird beim Öffnen ausgeführt"
    Öffne nur HTML aus einer Quelle, der du vertraust. Die Vorschau läuft getrennt von MatoLoop und blockiert externe Ressourcen, ist aber keine vollständige Netzwerksperre. Bette keine vertraulichen Daten ein. Beim Öffnen einer heruntergeladenen HTML-Datei außerhalb von MatoLoop gilt dieser Schutz nicht.

## Versionen ansehen und wiederherstellen

Nur **Session-Dateien** besitzen in MatoLoop gespeicherte Vollversionen. Öffne deren Versionsansicht zum Anzeigen, Herunterladen oder Aktivieren einer älteren Version. Aktivieren ersetzt den aktuellen Inhalt, erhält aber alle gespeicherten Versionen. Umbenennen und Verschieben erhalten Dateiidentität und Verlauf; Kopieren erzeugt eine eigenständige Datei. Für OneDrive verwaltest du den Verlauf direkt beim Anbieter.

Während eines Agentenlaufs siehst du bereits geänderte aktuelle Dateien, kannst betroffene Dateien aber nicht gleichzeitig ändern oder wiederherstellen. Am Laufende wird je tatsächlich geänderter Datei eine endgültige Version veröffentlicht. Bestätigte Aktionen erscheinen als **Dateiänderungen**; sie sind kein vollständiges Dateisystem-Audit. Für Repositoryvergleiche verwendest du [Git](git-und-worktrees.md#anderungen-ansehen).

!!! danger "Löschen entfernt den Verlauf"
    Das Löschen einer Datei entfernt ihren gesamten Versionsverlauf. Löschen eines Ordners wirkt rekursiv. Verweise in alten Nachrichten sind danach nicht mehr verfügbar. Prüfe den Pfad vor der Bestätigung.

## Speicherlimit prüfen

**Administration > Nutzung & Limits > Instanzlimits** legt Upload-, Vorschau- und optionale **Benutzer-Speicherlimits (MiB)** fest. Zum Benutzerlimit zählen der integrierte persönliche Speicher sowie Dateien, Vollversionen und reservierte endgültige Laufausgaben aller eigenen Sessions, auch archivierter oder automatisierter. OneDrive und Computerdateien zählen nicht dazu.

Ohne Limit ist der Speicher unbegrenzt. Wird es unter den vorhandenen Verbrauch gesenkt, bleiben Dateien lesbar, herunterladbar und löschbar; zusätzlicher Verbrauch wird blockiert. Neue Dateien überschreiben keine vorhandenen Pfade. Andere Dateiformate oder zu große Vorschauen bleiben, soweit zulässig, zum Download verfügbar.
