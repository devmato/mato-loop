# Dateien und Arbeitsordner verwenden

In der **Ablage** kannst du Dateien über mehrere Chats hinweg verwenden, auch ohne verbundenen Computer.

| Bereich | Zweck |
| --- | --- |
| Ablage → Sessions | Dateien und Versionen deiner eigenständigen Chats |
| Ablage → Projekte | Nach Projekt gruppierte Session-Ordner, keine zusätzlichen Projektdateien |
| Übrige Ablage | Dein persönlicher Speicher, integriert oder auf OneDrive |
| Computer-Dateien | Gewöhnliche Pfade auf dem ausgewählten Computer |

## In mehreren Chats an einer Datei arbeiten

1. Öffne **Ablage**. Wähle in der Pfadleiste das Ordnersymbol **Ablage**, um ganz nach oben zu gelangen. Alternativ gehe über **Zum übergeordneten Ordner** schrittweise nach oben.
2. Lege neben **Sessions** und **Projekte** einen eigenen Ordner an, etwa `Rechnungen`. Die beiden Systemordner verwaltet MatoLoop.
3. Öffne `Rechnungen` und wähle **Weitere Dateiaktionen → Als Arbeitsordner festlegen**. Der Agent verwendet diesen Ordner in diesem Chat für relative Ablagepfade. Bloßes Navigieren ändert ihn nicht.
4. Wähle in einem anderen Chat denselben Arbeitsordner oder nenne den vollständigen Pfad, etwa `/Rechnungen/Januar.pdf`.

Ohne Auswahl gilt der eigene Session-Ordner. Über **Zu dieser Session** gelangst du dorthin zurück und kannst ihn wieder als Arbeitsordner festlegen. Chat-Anhänge bleiben immer bei der Session. Die Wahl des Ordners ändert weder den Computer-Arbeitsordner noch die Zugriffsrechte des Agents. Du kannst andere eigene Chats in der Ablage öffnen, ohne den aktiven Chat zu wechseln. Der Agent kann Dateien anderer Chats nur im selben Projekt und mit entsprechenden Leserechten öffnen.

Um eine Session-Datei zu übernehmen, wähle bei der Datei **Kopieren** und im Zielordner **Weitere Dateiaktionen → „…“ einfügen**. Dabei entsteht eine unabhängige Kopie des aktuellen Inhalts. **Verschieben** ist nur innerhalb desselben persönlichen Speichers oder desselben Session-Ordners möglich. Lösche das Original nur, wenn du es und seinen Verlauf nicht mehr brauchst. Zwischen Ablage und Computer gibt es keine automatische Synchronisierung.

Wenn du einen Chat kopierst, übernimmt die Kopie einen Arbeitsordner innerhalb der Session nur, wenn der Ordner mitkopiert wurde. Ein persönlicher Arbeitsordner wird nicht übernommen. Wähle ihn in der Kopie erneut aus, wenn beide Chats an denselben Dateien arbeiten sollen.

## Persönlichen Speicher wechseln

Wähle in der **Ablage** unter **Weitere Dateiaktionen → Persönlicher Speicher** den **Integrierten Speicher** oder **OneDrive**. Für OneDrive brauchst du eine [Microsoft-365-Verbindung](integrationen.md) mit Dateizugriff. Wähle die Verbindung und gib einen vorhandenen, freigegebenen Ordner wie `/MatoLoop` an. Änderungen wirken direkt auf OneDrive. Verwende dort keine eigenen Einträge namens `Sessions` oder `Projekte` auf der obersten Ebene: Die Systemordner verdecken sie.

Die Auswahl gilt für alle deine Chats. Es werden keine Dateien übertragen. Wechsle zurück, um die bisherigen Dateien wieder anzuzeigen. Öffne Dateien im neuen Speicher neu und wähle dort gegebenenfalls den Arbeitsordner erneut. Bei einer OneDrive-Störung gibt es keinen automatischen Wechsel. Deine Session-Dateien und Versionen bleiben auf dem MatoLoop-Server verfügbar.

## Arbeitsordner auswählen

1. Wähle unter **Control Center > Session** den verbundenen Computer.
2. Öffne über das Ordnersymbol die Ordnerauswahl.
3. Wähle **Diesen Ordner auswählen**. Alternativ übernimm einen Ordner aus **Computer-Dateien**.

Das Suchsymbol rechts in der Ordnerauswahl öffnet ein Suchfeld in der Pfadleiste. Es filtert nur bereits geladene Ordner nach Namen, unabhängig von Groß- und Kleinschreibung; Unterordner werden nicht durchsucht. Über **Weitere Ordner laden** ergänzt du die Liste. Mit dem X oder `Esc` entfernst du den Filter und kehrst zur Pfadnavigation zurück.

Neue Sessions haben ohne ausdrückliche Auswahl oder Projektvorgabe keinen Arbeitsordner. Plan und Build benötigen einen zugänglichen Arbeitsordner. Unter Linux und macOS verwendest du absolute POSIX-Pfade, unter Windows etwa `C:/Users/Ada/workspace`. Beachte unter macOS zusätzlich die [Datenschutzrechte für geschützte Ordner](computer-und-terminal.md#unter-macos-mit-apple-silicon-installieren).

Beim Zurückwechseln stellt MatoLoop den zuletzt auf diesem Computer genutzten Arbeitsordner der Session wieder her, sofern er verfügbar und erlaubt ist. Eine ausdrückliche Ordnerwahl hat Vorrang. Ohne nutzbaren gemerkten Ordner bleibt der bisherige Pfad erhalten, wenn er auf dem Zielcomputer verfügbar und erlaubt ist und nicht zum zugewiesenen Worktree auf dem alten Computer gehört. Sonst verwendet MatoLoop den Startordner für neue Sessions auf dem Zielcomputer. Ist keiner verfügbar, kannst du trotzdem wechseln und den Ordner bei Bedarf auswählen. Plan und Build brauchen vor dem nächsten Lauf wieder einen Arbeitsordner.

Dein zugewiesener Git-Worktree und lokale Änderungen bleiben auf dem ursprünglichen Computer. Ist dort kein nutzbarer Ordner gemerkt, verwendet MatoLoop beim Zurückwechseln den Worktree, sofern er verfügbar und erlaubt ist. Für Git-Kurzbefehle in dieser Session wechsle zuerst dorthin. Dateien werden nicht übertragen, auch wenn der Pfad auf beiden Computern gleich lautet.

Eine Ordnerauswahl erlaubt Navigation im gewählten Baum, keine Datei- oder Shell-Aktionen. Diese unterliegen ihren eigenen [Rechten und Freigaben](freigaben-und-datenfreigabe.md). Computerwechsel des Modells benötigen ebenfalls passende Rechte. Bei Verbindungsverlust erfolgt kein automatischer Wechsel oder erneuter Versuch.

!!! warning "Keine Betriebssystem-Sandbox"
    Der Agent arbeitet mit den Rechten seines Betriebssystembenutzers. Deine direkten Aktionen in Computer-Dateien umgehen absichtlich Modellrichtlinien und können auf dessen erreichbare Pfade zugreifen. Eigentümer- und technische Linkprüfungen bleiben bestehen. Das Löschen deines MatoLoop-Kontos entfernt keine Computerdateien.

Für geschützte Computerdateien kann das Modell Lesen, Schreiben, Bearbeiten und Löschen mit Administratorrechten anfragen, wenn dein Agent dies unterstützt. Prüfe vor einer Löschfreigabe den Zielpfad und die Angabe **Rekursiv löschen**. Eine Passwortabfrage dient nur zur Anmeldung und ersetzt keine Aktionsfreigabe. Gelöschte Computerdateien haben keine MatoLoop-Wiederherstellung; eine rekursive Löschung kann bei einem Fehler oder Abbruch teilweise ausgeführt sein.

Native Linux-Dateioperationen folgen keinen symbolischen Links – auch nicht mit Administratorrechten. Das betrifft etwa viele Pfade unter `/sys/class`. Für solche Systemdiagnosen kann die Shell verwendet werden, sofern deren eigene Rechteprüfung den Zugriff erlaubt.

## Dateien hochladen und verwalten

Öffne **Ablage** oder **Computer-Dateien**. Dort kannst du Ordner öffnen, filtern und durchsuchen, Dateien hoch- und herunterladen, anlegen, umbenennen oder löschen. In **Computer-Dateien** kannst du auch direkt einen absoluten Pfad öffnen. **Ordner als ZIP herunterladen** ist für Session- und Computerordner verfügbar; große oder unsichere Dateibäume können abgelehnt werden.

Bis zu vier Dateien lassen sich gemeinsam auswählen und nacheinander hochladen. Für persönliche Dateien und Kopien zwischen Speichern gilt eine Grenze von 64 MiB pro Datei, für normale Chat-Anhänge bis zu 1 GiB. Niedrigere Instanz-, Anbieter- und Speicherkontingente gelten weiterhin. Vorschau-, Format- und Mediengrenzen bleiben getrennt.

Wenn du den aktiven Dateitab schließt, kehrst du zur **Ablage** oder zu **Computer-Dateien** zurück, je nachdem, wo du die Datei geöffnet hast. Der Ausgangstab muss dafür noch offen sein.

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

Sichtbare interaktive Vorschauen in eigenen Chats starten standardmäßig automatisch. Unter **Administration → Grundeinstellungen** kann ein Admin **Vor interaktiven Inhalten im Chat warnen** einschalten. Dann wählst du **Starten** und bestätigst die Ausführung. Ob der Agent neue Ansichten erstellen kann, lässt sich separat unter **Administration → Tools → Verfügbarkeit** beim Tool **Interaktive Ansicht** einstellen.

Öffne normale HTML-Anhänge im Control Center und wechsle wie bei Markdown über **Vorschau anzeigen** und **Quelltext anzeigen** zwischen Vorschau und Quelltext. Das gilt auch für HTML unter **Computer-Dateien**. Im Editor zeigt die Vorschau deinen aktuellen Entwurf, ohne ihn zu speichern. **Vor HTML-Vorschau in Dateien warnen** ist standardmäßig an und lässt sich unabhängig von der Chat-Warnung unter **Grundeinstellungen** ändern.

!!! warning "JavaScript wird beim Öffnen ausgeführt"
    Öffne nur HTML aus einer Quelle, der du vertraust. Die Vorschau läuft getrennt von MatoLoop und blockiert externe Ressourcen, ist aber keine vollständige Netzwerksperre. Bette keine vertraulichen Daten ein. Beim Öffnen einer heruntergeladenen HTML-Datei außerhalb von MatoLoop gilt dieser Schutz nicht.

## Versionen ansehen und wiederherstellen

Nur **Session-Dateien** besitzen in MatoLoop gespeicherte Vollversionen. Öffne deren Versionsansicht zum Anzeigen, Herunterladen oder Aktivieren einer älteren Version. Aktivieren ersetzt den aktuellen Inhalt, erhält aber alle gespeicherten Versionen. Umbenennen und Verschieben erhalten Dateiidentität und Verlauf; Kopieren erzeugt eine eigenständige Datei. Für OneDrive verwaltest du den Verlauf direkt beim Anbieter.

Während eines Agentenlaufs siehst du bereits geänderte aktuelle Dateien, kannst betroffene Dateien aber nicht gleichzeitig ändern oder wiederherstellen. Am Laufende wird je tatsächlich geänderter Datei eine endgültige Version veröffentlicht. Bestätigte Aktionen erscheinen als **Dateiänderungen**; sie sind kein vollständiges Dateisystem-Audit. Für Repositoryvergleiche verwendest du [Git](git-und-worktrees.md#anderungen-ansehen).

!!! danger "Löschen entfernt den Verlauf"
    Das Löschen einer Datei entfernt ihren gesamten Versionsverlauf. Löschen eines Ordners wirkt rekursiv. Verweise in alten Nachrichten sind danach nicht mehr verfügbar. Prüfe den Pfad vor der Bestätigung.

## Speicherlimit prüfen

**Administration > Instanzlimits** legt Upload-, Vorschau- und optionale **Benutzer-Speicherlimits (MiB)** fest. Zum Benutzerlimit zählen der integrierte persönliche Speicher sowie Dateien, Vollversionen und reservierte endgültige Laufausgaben aller eigenen Sessions, auch archivierter oder automatisierter. OneDrive und Computerdateien zählen nicht dazu.

Ohne Limit ist der Speicher unbegrenzt. Wird es unter den vorhandenen Verbrauch gesenkt, bleiben Dateien lesbar, herunterladbar und löschbar; zusätzlicher Verbrauch wird blockiert. Neue Dateien überschreiben keine vorhandenen Pfade. Andere Dateiformate oder zu große Vorschauen bleiben, soweit zulässig, zum Download verfügbar.
