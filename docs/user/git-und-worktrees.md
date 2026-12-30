# Mit Git und Worktrees arbeiten

Git läuft auf dem ausgewählten Computer mit dessen Git-Installation und Anmeldung. Es gibt keine eigene Git-Integration oder Backend-Clonefunktion. Die **Git**-App im Control Center zeigt Änderungen und verwaltet den Arbeitsbereich; Agentenaufträge verwenden die normalen Shell-Rechte.

Im Chat verwendet der Agent den ausgewählten Computer und Arbeitsordner. Wenn du einen Worktree auswählst, wird er zum Arbeitsordner der Session. Die Übersicht der Worktrees findest du weiterhin in der **Git**-App; sie wird nicht automatisch in den Chat geladen.

## Ein Repository verwenden

1. Wähle einen verbundenen Computer und einen zugänglichen Arbeitsordner mit Git-Repository.
2. Bei neuen Projekt-Sessions wird **Git** automatisch zum Control Center hinzugefügt, sobald im gewählten Projekt-Arbeitsordner ein Repository erkannt wird. Die App öffnet sich dabei nicht. Öffne **Control Center > Git > Repository**, um das Repository anzusehen. Fehlt im gewählten Workspace ein Repository, zeigt **Aktionen** nur **Git-Repository anlegen**. Dieser Agentenauftrag initialisiert Git ohne Commit oder Remote.
3. Für Projektvorgaben wähle in **Projekt bearbeiten** die Repository-Wurzel und speichere **Standard-Zielbranch** und **Standard-Arbeitsbereich**. Ein später angelegtes Repository wird beim erneuten Öffnen oder Prüfen erkannt.

Git-App und Befehlspalette allein erzeugen keinen Chat. Erst Sessionstart oder Agentenauftrag speichert die Unterhaltung.

## Repository-Regeln verwenden

Lege gemeinsame Coding-Vorgaben bevorzugt in `AGENTS.md` ab. Vorhandene Regeln anderer Coding-Werkzeuge musst du nicht kopieren: **Plan** und **Build** berücksichtigen auch `CLAUDE.md`, `GEMINI.md`, `.claude/CLAUDE.md`, `.github/copilot-instructions.md` und `.cursorrules`. Bei eigenen Agenten steuerst du das mit **Repository-Regeln automatisch laden** im Agenteneditor.

Regeln in Unterverzeichnissen gelten nur dort und darunter. Zusätzlich berücksichtigt MatoLoop passende Dateimuster aus `.github/instructions/**/*.instructions.md` (`applyTo`), `.claude/rules/**/*.md` (`paths`) und `.cursor/rules/**/*.mdc` (`globs`). Die Muster beziehen sich auf die Repository-Wurzel beziehungsweise das Verzeichnis mit `.claude` oder `.cursor`, nicht auf den Ablageordner der einzelnen Regeldatei. Cursor-Regeln mit `alwaysApply: true` gelten ohne Dateimuster. Regeln nur mit Beschreibung werden dem Agenten zur passenden Auswahl angeboten; manuelle Cursor-Regeln liest er erst, wenn du sie ausdrücklich mit Namen oder Pfad anforderst.

Alle passenden Dateien ergänzen sich. Spezifischere Verzeichnisregeln gehen allgemeineren vor; bei ungelösten Widersprüchen soll der Agent nachfragen. Lege deshalb dieselbe Vorgabe nicht in mehreren Dateien unterschiedlich ab.

Die Dateien brauchen normale Leserechte auf dem gewählten Computer; zusätzliche Regelordner brauchen auch Rechte zum Auflisten. MatoLoop lädt weder persönliche Regeln aus deinem Homeverzeichnis noch symbolische Links automatisch. Herstellerspezifische Einstellungen wie `excludeAgent` und automatische `@`-Importe werden nicht ausgewertet. Referenzierte Richtlinien kann der Agent bei Bedarf mit den normalen Dateitools lesen. Bei fehlenden Rechten, ungültigen Regeln oder erreichten Größen- und Kontextgrenzen erhält das Modell einen Hinweis auf unvollständige Regeln. Das Einlesen ersetzt keine technische Durchsetzung und erteilt keine zusätzlichen Toolrechte.

## Änderungen ansehen

**Git > Änderungen** vergleicht HEAD mit dem aktuellen Arbeitsstand. Die Liste enthält staged und unstaged Änderungen sowie neue, nicht ignorierte Dateien des Repositorys oder Worktrees. Auch eigene, bereits vorhandene Änderungen zählen mit. Die Zahlen sind kein Änderungsprotokoll einzelner KI-Antworten.

Im Chat zeigt **Dateiänderungen** für das Repository nur Dateien, die neu im Git-Diff auftauchen oder sich darin weiter ändern. MatoLoop vergleicht den Stand vor der ersten möglichen Änderung mit dem Stand am Laufende. Reine Lesezugriffe lösen keinen Vergleich aus. Bei unklaren Shell-Befehlen und beim Start eines Subagenten beginnt der Vergleich vorsorglich. Auch parallele Änderungen können deshalb auftauchen.

Die Zeilenzahlen und der geöffnete Diff beziehen sich auf den aktuellen Stand gegenüber HEAD. Bei sehr großen Dateien kann eine weitere Änderung mit gleicher Zeilenzahl unerkannt bleiben, wenn das Leselimit für Inhaltsvergleiche erreicht ist. Ist kein Vergleich möglich, etwa nach einem Commit oder einem Wechsel des Arbeitsordners, zeigt der Chat stattdessen die bestätigten Dateiaktionen.

Der Tab zeigt hinzugefügte Zeilen als grünes **+** und gelöschte Zeilen als rotes **−**, jeweils nur bei einer bekannten Anzahl größer null. Ohne solche Zeilenänderungen steht dort nur **Änderungen**; betroffene Dateien bleiben in der Liste sichtbar.

Ein Klick auf eine Datei öffnet den schreibgeschützten Diff im normalen Dateitab. Das Diff-Symbol schaltet zwischen Vergleich und Quelltext um. Ungespeicherte Entwürfe gehören nicht zum Git-Diff und bleiben beim Umschalten erhalten. Auf kleinen Flächen stehen die Vergleichsseiten untereinander.

Die Änderungsliste aktualisiert sich beim Öffnen und nach abgeschlossenen Läufen, solange die App sichtbar ist. Dabei bleibt die gewählte Ansicht erhalten. Wenn sich zum Beispiel Branch oder Remote außerhalb der App geändert haben, wähle **Aktualisieren**. Binärdateien, Submodule und Links haben keine Textvorschau; Textvergleiche sind auf 256 KiB je Seite begrenzt. Begrenzte Listen und fehlende Zähler werden gekennzeichnet. Git-Filterprogramme laufen bei dieser Ansicht nicht, daher kann sie von einem gefilterten Git-Diff abweichen.

Unter **Git > Review** prüfst du standardmäßig dieselben nicht committeten Änderungen wie unter **Änderungen**. Wähle im Menü statt **Gegen HEAD** den Zielbranch, um auch bereits committete Änderungen seit dem gemeinsamen Ausgangspunkt zu prüfen. Das funktioniert auch im losgelösten Worktree. Dein Browser merkt sich die Auswahl pro Session. Ältere MatoLoop Agents bieten weiterhin nur den Zielbranch-Vergleich an.

Beim Scrollen durch einen Diff bleibt die Kopfzeile mit Dateipfad und **Gesichtet** oben sichtbar. Setze das Häkchen, sobald du die Datei geprüft hast. Der Diff klappt ein und die Ansicht springt zur nächsten Datei. Der Fortschritt bleibt in der Session für jeden Vergleich getrennt und auf allen Geräten erhalten. Geänderte Diffs sind wieder offen. Die Häkchen lösen keinen Push aus.

Markiere Text im Diff und wähle das Kommentarsymbol. Kommentare bleiben in diesem Browser, lassen sich aber in den Chatentwurf übernehmen. Gelöschte Zeilen werden dabei als **Alter Stand** gekennzeichnet.

## Commits ansehen

Öffne **Git > Commits**, um ab `HEAD`, für einen einzelnen Branch oder für **Alle Branches** durch die Historie zu blättern. Bereits lokal bekannte Remote-Branches stehen ebenfalls zur Auswahl. Die Ansicht wechselt keinen Branch und ruft nichts vom Remote ab.

Klicke auf einen Commit, um seine Datei-Diffs zu sehen. Bei Merge-Commits ist der erste Vorgänger die Vergleichsbasis.

## Einen getrennten Worktree starten

Um einen Worktree in MatoLoop anzulegen, brauchst du ein Projekt mit konfiguriertem Computer und Repository sowie eine Vorlage mit **Worktrees verwenden**. **Coding** aktiviert die Option standardmäßig.

1. Wähle vor dem Sessionstart unter **Arbeitsbereich** **Neuer Worktree**.
2. Prüfe den lokalen Zielbranch. Er muss einen Commit besitzen.
3. Starte die Session. Ist **Remote vor Git-Aktionen abrufen** eingeschaltet, versucht MatoLoop, den Zielbranch vom ausgewählten Remote abzurufen. Der neuere, linear passende lokale oder Remote-Commit wird zur Basis der getrennten Arbeitskopie, zunächst ohne eigenen Branch (**Losgelöster Stand**, technisch Detached HEAD).

Mit einem aktuellen MatoLoop Agent bekommen neue Worktrees Ordnernamen wie `silent-otter`. Das übergeordnete Projektverzeichnis und die Namen bestehender Worktrees bleiben unverändert.

Kann MatoLoop den neuen Worktree nicht anlegen, wartet die Session vor der ersten Modellanfrage auf deine Entscheidung. Deine Nachricht und Anhänge bleiben erhalten. Bei einer leeren Session erscheint die Frage mit der ersten Nachricht.

- **Erneut versuchen** startet die Anlage noch einmal. Scheitert der Versuch, siehst du die Frage mit dem aktuellen Grund erneut.
- **Ohne Worktree fortfahren** verwendet das angezeigte Verzeichnis. **Änderungen dort sind nicht isoliert.** Diese Option erscheint nur, wenn ein Verzeichnis bekannt ist.
- **Abbrechen**, **Ablehnen** oder eine leere Antwort stoppt die Ausführung. Die Session bleibt erhalten. Eine neue Chatnachricht ersetzt keine Zustimmung zur Arbeit ohne Worktree.

Beim Anlegen bleiben der ursprüngliche Checkout und der lokale Zielbranch unverändert, auch bei uncommitteten Änderungen oder einem anderswo ausgecheckten Zielbranch. Ist der Abruf nicht möglich, fehlt der Remote-Branch oder sind die Stände auseinander gelaufen, verwendet MatoLoop den lokalen Commit und speichert einen Host-Hinweis im Chat. Ohne ausgewählten Remote oder bei ausgeschaltetem Abruf wird direkt der lokale Stand verwendet. Bereits erstellte Worktrees und eingefrorene Vorbereitungsstände werden nicht erneut aktualisiert.

**Remote vor Git-Aktionen abrufen** stellst du in den Projekt-Einstellungen ein. Im **Control Center > Git > Repository** öffnet **Projektvorgaben** diesen Dialog. Die Einstellung gilt für alle Sessions des Projekts: beim Anlegen neuer Worktrees und beim lokalen Übernehmen. Ohne Projekt bleibt der Abruf eingeschaltet. Das Speichern startet keinen Abruf und aktualisiert keinen vorhandenen Worktree.

Du und der Agent können in diesem Worktree normal arbeiten und committen. Für eine Veröffentlichung wählt der Agent einen passenden Remote-Branch; ein lokaler Branch ist auch für Pull Requests und lokale Merges nicht nötig. Uncommittete Änderungen bleiben im ursprünglichen Verzeichnis. Laufende Sessions desselben Projekts verhindern das Anlegen nicht. Bestehende Worktrees behalten ihre Branches. **Lokal** und die Auswahl eines bestehenden Worktrees erstellen keinen Branch.

!!! warning "Worktrees isolieren nicht die ganze Umgebung"
    Mehrere Sessions können denselben Worktree und damit Dateien und Änderungen teilen. Worktrees teilen Git-Metadaten; das ursprüngliche Repository muss erreichbar bleiben. `.env`-Dateien, Abhängigkeiten, Prozesse, Ports und Datenbanken werden nicht automatisch kopiert oder getrennt.

## Arbeitsbereich oder Branch wechseln

Wechselst du oder der Agent etwa in den Unterordner `src` eines anderen Worktrees, prüft `/git-review` diesen Worktree. Uncommittete Änderungen bleiben in der bisherigen Arbeitskopie.

Die Session merkt sich die letzte manuelle Zielauswahl für die jeweilige Arbeitskopie. Wählst du im Projekt-Repository auf dem Projektcomputer einen Remote, wird er auch zur Projektvorgabe. Der Zielbranch bleibt eine eigene Auswahl der Session.

Unter **Git > Repository** findest du unterhalb der **Aktionen** die **Einstellungen**. Dort öffnen die Bearbeiten-Symbole die Dialoge für Arbeitsbereich, Branches und Remote. Die Arbeitsbereich- und Branchlisten kannst du auch während eines Auftrags durchsuchen und schließen. Markiere einen Arbeitsbereich und wähle **⋮ > Aktivieren**; bei Branches übernimmt **Wechseln** die Auswahl. Ein Wechsel verschiebt keine Dateien und kopiert keine Freigaben. Beende laufende Aufträge vor dem Wechsel. Speichere vor einem Branchwechsel die Editoränderungen im betroffenen Arbeitsbereich; ein neuer Branch ohne Checkout benötigt das nicht. Vor dem Wechsel des Session-Arbeitsbereichs müssen weiterhin alle Editorentwürfe gesichert sein.

Neben dem Arbeitsbereichsnamen stehen die Titel der Sessions, deren Arbeitsordner dort oder in einem Unterordner liegt. Klicke einen Titel an, um die Session zu öffnen, ohne den Arbeitsbereich zu wechseln. **Arbeitsbereich suchen** findet auch vollständige Titel, die in der Zeile gekürzt angezeigt werden. Keine Session reserviert einen Worktree.

**Geändert** kennzeichnet uncommittete Änderungen einschließlich neuer, nicht ignorierter Dateien. Prüfe bei Bedarf mit **Aktualisieren**; nicht prüfbar bedeutet nicht sauber.

Ein Branchwechsel betrifft alle Sessions dieses Arbeitsbereichs. Belegte Branches können nicht nochmals ausgecheckt werden. Bei Blockern wird nichts automatisch committet, gestasht oder verworfen.

Beim Wechsel von einem losgelösten Stand warnt die Git-App vor dem möglichen Verlust von Commits, die durch keinen Branch gesichert sind. Du kannst trotzdem bestätigen und wechseln. Möchtest du die Commits behalten, integriere sie vorher oder sichere sie mit **Branch erstellen** am aktuellen Stand.

## Remote einrichten und veröffentlichen

**Abschließen** und **Lokal übernehmen** beachten dieselbe Abruf-Einstellung. Der Agent ruft den Remote bei Bedarf erneut ab, berücksichtigt neue linear passende Zielcommits und prüft die Integration. Scheitert der Abruf oder divergieren die Zielstände, führt er den lokalen Ablauf mit einem Hinweis fort. Konflikte innerhalb der Aufgabe löst er nach den normalen Git-Regeln; Schutz vor Datenverlust und die Freigaben bleiben bestehen. Ein Push erfolgt weiterhin nur auf ausdrücklichen Auftrag. Zwischen Abruf und späterem Push können weitere Remote-Commits hinzukommen; ein erfolgreicher Abruf garantiert deshalb keinen späteren Push-Erfolg.

Unter **Git > Repository > Einstellungen** wählst du einen vorhandenen Remote oder beauftragst über **Einrichten/Bearbeiten** den Agenten, seine Adresse zu ändern. Verwende HTTPS-/SSH-Adressen ohne Zugangsdaten; richte die Anmeldung auf dem Computer ein.

Eine Adressänderung betrifft alle Worktrees. Prüfe deshalb vor dem Veröffentlichen, ob der gewählte Remote noch auf das beabsichtigte Repository zeigt. Du musst eine geänderte Adresse nicht erneut für jede Session bestätigen. Ein nachträglich eingerichteter Remote setzt den Worktree nicht zurück.

Beim Veröffentlichen gilt zuerst deine Remote-Auswahl, dann die Projektvorgabe. Ist beides offen, verwendet MatoLoop die Git-Push-Konfiguration, sonst `origin` oder den einzigen vorhandenen Remote. Lässt sich kein Ziel bestimmen, fragt der Agent nach, sofern es Remotes zur Auswahl gibt. Lokale Arbeit und Review sind auch ohne Remote möglich.

Unter **Git > Repository > Aktionen** wählst du den [gewünschten Schritt](#nach-einer-umsetzung-automatisch-abschlieen). Unter **Einzelaktionen** findest du unter anderem **Erkunden** (`/git-explore`) und **Nur prüfen** (`/git-review`). **Erkunden** erklärt die bestehende Codebasis anhand von Fundstellen, ohne sie zu ändern. Gib im Chat bei Bedarf ein Thema an, etwa `/git-explore Wie wird die Projektkonfiguration geladen?`. **Nur prüfen** bewertet dagegen vorhandene Änderungen.

Vor der Übernahme setzt der Agent eigene, unveröffentlichte Aufgabencommits per Rebase auf den Zielstand und prüft das kombinierte Ergebnis. Ist der Zielstand bereits enthalten, entfällt der Rebase. Veröffentlichte, geteilte, fremde oder Merge-Commits sowie ein unklarer Veröffentlichungsstand führen vor dem Umschreiben zu einer Rückfrage. Es gibt keinen automatischen Ersatz durch einen Merge oder Force-Push. Die Übernahme ins ursprüngliche Checkout bleibt ein Fast-forward; bestehende Zielcommits werden nicht umgeschrieben.

Der Agent prüft zuerst den Diff und neue Dateien. Bei konkreten Risiken oder offenen Fragen liest er gezielt weiteren Code. Ergebnisse dieser Unterhaltung gelten weiter, solange Code, Umfang und Prüfbedingungen unverändert sind. Ein Commit allein ändert daran nichts. Bei der Nachprüfung prüft der Agent offene Befunde, Änderungen seit dem letzten Review und deren Auswirkungen, auch nach einem neuen Zielstand. Kann er die Änderungen nicht sicher abgrenzen, prüft er den unklaren Bereich erneut. Fehlende Checks holt er nach. Berechtigungen, aktuelle Zielprüfungen und offene Fehler bleiben verbindlich.

Die Git-Befehle bleiben auch ohne Remote, passenden Worktree oder verbundenen Computer
auswählbar. Der Agent prüft die Git-Voraussetzungen bei der Bearbeitung und erklärt fehlende
Voraussetzungen oder fragt nach. **Abschließen** funktioniert direkt im aktuellen Checkout,
wenn dort bereits der konfigurierte Zielbranch ausgecheckt ist: Nach nötigem Review, sicheren
Korrekturen innerhalb der Aufgabe, betroffenen Checks und Aufgabencommit ist Schluss, ohne
Integration, separaten Worktree oder Push. Andernfalls brauchst du dafür wie für Merge und Pull Request einen
separaten Worktree. Er darf auf einem losgelösten Stand stehen; ein vorhandener Arbeitsbranch muss sich vom Zielbranch unterscheiden. Fehlt ein passender Worktree, fordert dich
der Agent zur Auswahl in der Git-App auf; er wechselt den Arbeitsbereich nicht eigenmächtig.
Ist ein ausgewählter Computer nicht erreichbar, kann die normale Nachrichtenqueue den Versand
anhalten. Stelle die Verbindung wieder her und setze den Versand fort. Schreibgeschützte
Sessions und die Prüfungen für Zugriff, Arbeitsbereich und geänderte Publikationsziele bleiben geschützt.

**Nur pushen** prüft den aktuellen Stand: Ist der Worktree-Commit bereits vollständig im lokalen
Zielbranch enthalten, veröffentlicht der Agent den aktuellen Zielbranch. Dabei werden auch
zwischenzeitlich integrierte Commits anderer Aufgaben veröffentlicht. Andernfalls veröffentlicht
er den Worktree-Stand unter dem von dir genannten Branch, einer passenden bestehenden
Branch-/Upstream-Zuordnung oder dem eigenen, nicht technischen Branchnamen.
Bei einem losgelösten Stand oder technischen Worktree-Namen wie `worktree-77946357` fragt
er nach dem Veröffentlichungsbranch, sofern du ihn nicht bereits genannt hast. Du kannst
ausdrücklich auch die Veröffentlichung unter einem technischen Namen beauftragen.
Die Projektregeln gelten weiterhin. Für einen Pull Request veröffentlicht der Agent den geprüften
Commit unter dem gewählten Remote-Branch und verwendet diesen ausdrücklich als PR-Quelle.
Der lokale Branch oder losgelöste Stand bleibt erhalten, damit ein erneuter Versuch nicht am eigenen Branchwechsel scheitert.
Ein anderer Remote-Branchname erfordert keine Umbenennung eines bestehenden lokalen Branches.
Du darfst Worktree-Commits bereits vor einem Abschluss oder lokalen Merge veröffentlichen;
auch ein vorhandener Pull Request ist dafür nicht nötig. **Nur pushen** lässt uncommittete Änderungen
unberührt und führt keinen Commit, Fetch, Merge, Rebase, Reset oder Force-Push aus.

**Abschließen**, die lokale Integration mit `/git-merge` und **Pull Request** erlauben nötige Commits eindeutig zugehöriger Aufgabenänderungen im Session-Checkout. Dafür ist kein Häkchen nötig. Sind die Änderungen bereits committet, fährt der Agent ohne weiteren Aufgabencommit fort. Bei unklarer Auswahl fragt er nach; fremde Änderungen, bestehende fremde Staging-Auswahlen und Secrets dürfen nicht mitcommittet werden. Die aktuellen Repository-Anweisungen und referenzierten Richtlinien gelten für Branches, Commit-Nachrichten einschließlich Sprache und Trailern, Integration, Veröffentlichung und nötige Prüfungen. Bei widersprüchlichen Vorgaben fragt der Agent nach.

**Pull Request** arbeitet im getrennten Quell-Worktree: Der Agent übernimmt bei Bedarf den abgefragten Remote-Zielstand, prüft die Änderungen, pusht den geprüften Commit normal auf den gewählten Veröffentlichungsbranch und erstellt oder aktualisiert den vorhandenen PR. Bei Konflikten, notwendigen Review-Befunden oder fehlgeschlagenen Checks stoppt er ohne Reparatur. Der lokale Zielbranch bleibt unverändert; der PR wird nicht automatisch gemergt. Verwende für die spätere Übernahme beim Hoster Squash oder Rebase statt eines Merge-Commits.

Du kannst im Auftrag ausdrücklich nur vorhandene Commits freigeben, beispielsweise `/git-merge nur vorhandene Commits übernehmen`. Diese Einschränkung geht vor. Verhindern verbleibende Änderungen einen sauberen Worktree, stoppt der Agent, statt sie zu committen oder zu verwerfen. **Nur prüfen** bleibt schreibgeschützt; **Nur pushen**, **Pull (Fast-forward)** und die Einrichtung von Repository oder Remote erstellen keine Commits.

Die Rückmeldung beginnt mit Aktion und Ergebnis. Darunter nennt der Agent nur relevante
Details wie Commit, Zielbranch, PR-Link, ausgeführte Prüfungen oder offene Punkte.
Zu jedem als Ergebnis genannten Commit zeigt er neben dem Hash die vollständige gespeicherte
Commit-Nachricht aus Git: Titel, gegebenenfalls Beschreibung und Trailer wie `Release-Note`.
Der Text bleibt unverändert, auch wenn eine spätere Integration blockiert ist.
Reviews trennen notwendige Korrekturen von optionalen Verbesserungen und nummerieren
Befunde, damit du gezielt darauf verweisen kannst. Die Antwort folgt deiner
[Sprachvorgabe](webrecherche-und-quellen.md#webseiten-abrufen); Git-Bezeichner und
zitierte Commit-Titel bleiben unverändert. Bei Fehlern muss die Antwort zwischen bereits
abgeschlossenen Schritten und dem noch offenen Teil unterscheiden.

**Prüfen**, **Abschließen** und die Prüfungen bei Merge oder Pull Request folgen denselben
Kriterien: Fehler, Sicherheit und Datenerhalt, parallele Nutzung und erwartete Last,
fehlende Tests für riskante Logik, relevante Geschwindigkeitsprobleme und unnötige Komplexität.
Ein Befund braucht einen konkreten Nachteil und die kleinste vollständige Korrektur.
Eine Vereinfachung ist nur nötig, wenn die Änderung die Wartung nachweislich erheblich erschwert,
etwa durch doppelte Logik oder unnötige Abhängigkeiten. Lesbarkeit und Schutzprüfungen gehen vor
weniger Codezeilen. Optionale Vereinfachungen blockieren keinen Merge und erlauben keine zusätzlichen Umbauten.

### Nach einer Umsetzung automatisch abschließen

Mit **Planen** (`/git-plan`) erstellst du einen technischen Umsetzungsplan direkt im Chat. Beschreibe die Aufgabe im Befehl, etwa `/git-plan Wie können wir die Suche offline verfügbar machen?`, oder beziehe dich auf die bisherige Unterhaltung. Der Hauptagent darf die Recherche abgeben, trifft die technischen Entscheidungen aber selbst. Er beschreibt Arbeitspakete, Abhängigkeiten, betroffene Dateien und Schnittstellen, Fehlerfälle sowie konkrete Abnahmekriterien und Prüfverfahren. Er legt keine Plandatei an, ändert keinen Code und führt keine Tests aus.

Besprich nötige Änderungen am Plan im Chat. Wähle anschließend unter **Git > Repository** den gewünschten Schritt. Du kannst auch einen bereits besprochenen Plan verwenden, ohne vorher **Planen** aufzurufen.

- **Umsetzen** (`/git-implement`) verwendet den Plan und deine letzten Korrekturen. Der Agent prüft das Zusammenspiel der Änderungen, behebt notwendige Fehler im vereinbarten Umfang und prüft die Korrekturen. Er erstellt keinen Commit. Wie sich die Arbeit verteilen lässt, erklärt [Rückfragen und delegierte Aufgaben](chat-und-sessions.md#ruckfragen-und-delegierte-aufgaben).
- **Prüfen** (`/git-check`) setzt zuerst offene Teile des Plans um und meldet anschließend die Reviewbefunde, ohne sie zu beheben oder zu committen. Ein leerer Diff überspringt die Umsetzung nicht. Ist der Auftrag unklar, fragt der Agent nach.
- **Lokal mergen** behebt nötige Befunde im Rahmen des Plans, prüft erneut, committet bei Bedarf und übernimmt die Änderungen lokal. Arbeitest du bereits auf dem Zielbranch, entfällt der Merge.
- **Mergen & pushen** (`/git-publish`) schließt **Lokal mergen** ein und veröffentlicht den gesamten Zielbranch, einschließlich bereits integrierter Commits anderer Aufgaben. **Pull Request** (`/git-publish-pr`) ist die Alternative: Der Agent prüft, committet bei Bedarf und pusht den Aufgabenbranch, um einen PR zu öffnen oder zu aktualisieren. Er mergt nicht und stoppt bei ungelösten Befunden oder fehlgeschlagenen Checks.

Bei **Mergen & pushen** prüft der Agent vor dem Push den aktuellen Stand des Remote-Zielbranches, auch wenn der optionale Abruf für die lokale Übernahme aus ist. Ist nur der Remote weiter, zieht er den sauberen lokalen Zielbranch per Fast-forward nach. Sind beide Seiten weitergelaufen, setzt er die linearen, nachweislich unveröffentlichten lokalen Commits auf den Remote-Stand und prüft das Ergebnis. Bei einem Konflikt bricht er diesen Rebase ab; wenn die Synchronisierung nicht sicher möglich ist oder Prüfungen scheitern, pusht er nicht. Es gibt keinen Force-Push.

Der Auftrag ergänzt nur fehlende oder veraltete Review- und Check-Ergebnisse, behebt notwendige Befunde sicher innerhalb der Aufgabe und prüft betroffene Bereiche erneut. Gültige Vorarbeiten verwendet er wie die Einzelaktionen weiter. Erst ohne notwendige Korrekturen, fehlgeschlagene Checks oder fehlende Entscheidungen darf er Aufgabenänderungen committen. Auf dem konfigurierten Zielbranch braucht der lokale Abschluss keinen zusätzlichen Merge. Andernfalls folgt die getrennte Worktree-Integration per Rebase nur bei Bedarf und Fast-forward ins ursprüngliche Checkout. Neue Merge-Commits entstehen nicht. Fragen und reine Analysen berechtigen nicht zu diesen Git-Schritten.

Die Buttons reihen normale Befehlsnachrichten ein, auch während einer laufenden Antwort. Dein Entwurf bleibt erhalten. Vor dem Start eines eingereihten Git-Auftrags oder einer Wiederholung prüft MatoLoop erneut Computer, Arbeitsordner und Git-Zustand. Möchtest du den Auftrag nach einem Wechsel im neuen Ordner ausführen, entferne den wartenden Auftrag aus der [Nachrichtenqueue](chat-und-sessions.md#wahrend-einer-antwort-eingreifen) und sende ihn neu.

Beim lokalen Merge, auch vor dem Push mit `/git-publish`, löst der Agent klare Konflikte im eigenen Worktree ohne Rückfrage. Er behebt Integrationsfehler und führt die betroffenen Prüfungen erneut aus. Bleibt die Absicht unklar oder ist keine sichere Lösung möglich, erklärt er das Problem und fragt mit Optionen und Empfehlung nach. Relevante Sessions desselben Projekts darf er dafür gezielt lesen; gespeicherte Memories und projektfremde Unterhaltungen bleiben an einen ausdrücklichen Abrufauftrag gebunden. Ungespeicherte Editoränderungen musst du vorher sichern. Ohne eigenen Auftrag gibt es keinen Push, Pull Request oder Worktree-Abbau. Die Prüfungen sind Agentenarbeit, kein unabhängiger Nachweis der Fehlerfreiheit.

Bei der getrennten lokalen Integration kann der Agent den committeten Zielbranch in seinen sauberen Worktree einarbeiten und dort prüfen,
während im ursprünglichen Verzeichnis noch uncommittete Änderungen liegen oder ein anderer Branch
ausgecheckt ist. Dieses Verzeichnis bleibt dabei unverändert. Erst direkt vor der Rückintegration
müssen beide Arbeitsbäume sauber und das ursprüngliche Verzeichnis auf dem Zielbranch sein.
Ist der Zielbranch inzwischen weitergelaufen, übernimmt er die neuen Commits und prüft die betroffenen Integrationsbereiche erneut. Er wechselt keine Branches automatisch und verschiebt keine Benutzerarbeit. Auch wenn Git-Befehle im Ziel-Checkout laufen, bleibt das Arbeitsverzeichnis der Session unverändert.

Vor einer Rückfrage wegen des ursprünglichen Verzeichnisses prüft der Agent aktuelle Tool-Hinweise
auf laufende Arbeit oder vorübergehende Git-Sperren. Sind diese bestätigt, soll er warten, später
erneut prüfen und selbstständig fortfahren; unabhängige erlaubte Schritte erledigt er inzwischen.
Geänderte Dateien allein belegen keine laufende Arbeit. Fremde Änderungen werden nicht automatisch
committet, gestasht, zurückgesetzt oder verworfen. Nur notwendige Entscheidungen oder Eingriffe
führen zu einer Rückfrage; mit dem normalen Stoppknopf brichst du ab. Es gibt keine zusätzliche
Merge-Warteschlange, automatische Erkennung externer Agenten oder garantierte Sperre gegen externe
Schreibzugriffe. Nach einem Backend-Neustart werden unterbrochene Läufe als fehlgeschlagen gemeldet;
prüfe vor einem neuen Versuch den tatsächlichen Git-Zustand.

**Pull (Fast-forward)** aktualisiert den Zielbranch im Hauptarbeitsordner des Repositorys. Der Vorgang stoppt bei lokalen Änderungen oder wenn kein Fast-forward möglich ist.

Sessions reservieren weder Arbeitsbereiche noch gemeinsame Git-Metadaten. Eine andere laufende oder wartende Session blockiert deshalb keine neuen Chats oder Git-Aufträge. Der Agent muss konkrete Konflikte anhand des aktuellen Zustands erkennen und behandeln. Parallele Änderungen im selben Arbeitsbereich können sich trotzdem beeinflussen; nutze für unabhängige Aufgaben getrennte Worktrees.

## Worktree entfernen

Entferne einen Worktree im Arbeitsbereich-Dialog der Git-App oder aktiviere beim Löschen einer Projekt-Session **Worktree ebenfalls entfernen**. Die Option ist standardmäßig aus. Wenn du sie aktivierst, wird der Worktree beim Bestätigen sofort entfernt – auch mit **In den Papierkorb**. Scheitert die gewählte Entfernung, bleibt die Session erhalten.

Beim [Wiederherstellen aus dem Papierkorb](anmeldung-und-oberflaeche.md#papierkorb) bleibt ein nicht entfernter Worktree unverändert. Wurde er entfernt, legt MatoLoop nach Möglichkeit einen neuen Worktree aus dem letzten Commit an. Ist das nicht möglich, etwa bei einem nicht verbundenen Rechner, wird nur die Session wiederhergestellt. Versuche es bei verfügbarem Rechner in der Git-App mit **Worktree neu anlegen** erneut. Ist der Commit nicht mehr verfügbar, kannst du im Arbeitsbereich bewusst einen neuen Worktree vom aktuellen Zielbranch erstellen.

Fehlen Löschrechte in einem Verzeichnis, ist **Worktree ebenfalls entfernen** im Löschdialog deaktiviert; der Grund nennt den betroffenen Pfad. Die Session kannst du ohne Worktree entfernen. Vor der tatsächlichen Entfernung werden die Rechte erneut geprüft. Prüfe Zugriffsrechte und Eigentümer; MatoLoop ändert keine Rechte automatisch. Gleichzeitige Dateiänderungen können trotz Vorprüfung zu einem späteren Fehler führen.

Vorhandene Branches bleiben erhalten; andere betroffene Sessions wechseln nach Prüfung ins lokale Projektverzeichnis. Der Löschdialog zeigt diese Sessions an. Hat sich die Zuordnung vor dem Löschen geändert, bricht die Entfernung ab; öffne den Dialog dann erneut. Aktive Aufträge mit überlappendem Arbeitspfad und gesperrte Worktrees verhindern die Entfernung; Aufträge in anderen Worktrees desselben Repositorys nicht. Auch eingereihte oder auf Freigabe beziehungsweise Antwort wartende Aufträge gelten als aktiv. Ein losgelöster Stand verhindert die bestätigte Entfernung nicht; ein vorheriger Merge oder Sicherungsbranch ist nicht vorgeschrieben.

Du kannst einen Worktree auch direkt mit `git worktree remove <pfad>` entfernen. Beende vorher laufende Aufträge: Git kennt MatoLoops Aufträge nicht. Beim nächsten normalen Chat-Auftrag bleibt deine Nachricht gesendet. Fehlt das Arbeitsverzeichnis, wechselt MatoLoop zum Standardverzeichnis des Projekts auf demselben Computer, sofern es erreichbar und zugelassen ist. Der Host zeigt den Wechsel im Chat an. Wartende normale Nachrichten für das fehlende Verzeichnis laufen dort ebenfalls weiter. Ist kein nutzbares Verzeichnis verfügbar, wähle einen Arbeitsbereich und nutze **Wiederholen** an der Hostmeldung. Git-Aufträge wechseln ihren Arbeitsbereich nicht automatisch.

!!! danger "Lokale Dateien werden unwiderruflich gelöscht"
    Beim Entfernen gehen uncommittete Änderungen sowie zusätzliche und ignorierte Dateien wie `.env` verloren. Commits, die durch keinen Branch gesichert sind, können danach verloren gehen. Prüfe und sichere alles, was du behalten möchtest, vor der Bestätigung: integriere die Commits oder lege am aktuellen Stand einen Branch an. Es gibt keinen automatischen Commit, Stash oder Sicherungsbranch. Auch ein späterer Fehler beim Löschen der Session stellt den entfernten Worktree nicht wieder her.
