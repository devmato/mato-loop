# Anmeldung und Oberfläche

## Anmeldung

MatoLoop verwendet eine lokale Cookie-Anmeldung. Geschützte Seiten leiten zur Anmeldung weiter; **Abmelden** beendet sie. Je nach Einrichtung kannst du dich auch [mit Microsoft 365 anmelden](betrieb-und-datensicherung.md#anmeldung-mit-microsoft-365-einrichten). Das erste Konto ist Administrator. Unter **Konto** änderst du dein Passwort; dadurch werden bestehende Anmeldungen dieses Kontos beendet.

Unter **Administration > Benutzer & Zugriff > Benutzer** können Administratoren Konten anlegen, Passwörter zurücksetzen, Konten aktivieren oder deaktivieren und [Gruppen zuweisen](betrieb-und-datensicherung.md#zugriffe-uber-gruppen-steuern). Ein Konto muss vor dem Löschen deaktiviert sein. Das eigene Konto und der letzte aktive Administrator sind geschützt.

Administratorrechte erlauben gemeinsame Konfiguration und Kontoverwaltung, keinen Zugriff auf persönliche Inhalte anderer Benutzer. Beim Löschen eines Kontos entfernt MatoLoop dessen Datenbankdaten und Backend-Sessionbäume; Computerdateien und externe Daten bleiben beim jeweiligen Dienst.

## Navigation

Wähle im Benutzermenü **Einstellungen** für dein Konto oder **Administration** für die gesamte Instanz. Öffne einen Bereich und wähle den passenden Tab, etwa **Modelle & Nutzung > Provider**. Ist nur eine Ansicht für dich verfügbar, öffnet sie sich direkt ohne Tableiste. Auf Detailseiten führt dich der Link vor dem Namen des Eintrags zurück zur Liste.

Auf dem Desktop ist die Seitenleiste zunächst geöffnet. Öffnest oder schließt du sie selbst, merkt sich die App deine Wahl lokal. Bleibt neben dem Control Center zu wenig Platz, klappt die Seitenleiste vorübergehend ein. Sobald wieder Platz ist, kehrt sie zu deiner Wahl zurück. Auf kleinen Bildschirmen öffnet sie sich über dem Inhalt.

Die Seitenleiste enthält **Home**, **Assistent**, **Automationen**, **Projekte** und **Sessions** in dieser Reihenfolge sowie Suche, **Variablen & Secrets**, **Archiv**, direkt darunter **Papierkorb** und das Benutzermenü. **Assistent** öffnet deinen persönlichen Chat ohne Einrichtung. **Home** und das Anwendungslogo führen zur Startübersicht. Statussymbole zeigen aktive Arbeit, offene Anfragen und ungelesene Antworten. Projekt-Sessions werden beim Aufklappen geladen; **Mehr anzeigen** lädt weitere Einträge. Listenfehler können direkt erneut versucht werden.

Der persönliche Chat erscheint nicht zusätzlich unter **Sessions**. Home zeigt zuletzt aktive Unterhaltungen, offene Anfragen, kommende Automationen und Computerstatus. Manche Übersichtselemente sind auf kleinen Bildschirmen ausgeblendet; der Chat bleibt nutzbar. Eine ausdrückliche neue Unterhaltung öffnet einen leeren Entwurf.

Klicke auf eine Projektzeile, um ihre Sessions ein- oder auszuklappen. Die Ordnerkontur zeigt, ob das Projekt geöffnet ist. In der Session-Tab-Leiste erkennst du das Projekt am selben Kürzel und Farbton.

Wähle **Session-Link kopieren** oder **Session-ID kopieren** im Aktionsmenü der Session auf **Home** oder in der Seitenleiste. Bei offenen Tabs geht das auch per Rechtsklick oder langem Drücken. In der Mac-App findest du beide Aktionen für die aktive Session unter **Tabs**. Der Link vergibt keine Zugriffsrechte. Neue Entwürfe haben noch keine Session-ID.

Unter **Projekt bearbeiten** kannst du ein **Projektkürzel** aus bis zu zwei Buchstaben oder Ziffern und eine **Projektfarbe** aus der Palette wählen. Lass das Kürzel leer, um es aus dem Projektnamen abzuleiten. **Automatisch** vergibt die Farben in der Erstellungsreihenfolge der Projekte und beginnt nach zehn Farben wieder von vorne. Beim Archivieren oder Löschen können automatische Farben nachrücken; manuell gewählte Farben bleiben gleich. Der Farbton bleibt beim Wechsel zwischen Hell- und Dunkelmodus wiedererkennbar.

Unter **Zuletzt aktiv** auf Home findest du die sechs zuletzt aktiven Sessions und zusätzlich alle laufenden Sessions, Sessions mit offenen Freigaben oder Rückfragen sowie Sessions mit ungelesenen Antworten. Beim Öffnen zählt die neueste Nutzernachricht, Rückfrage, Freigabeanfrage oder fertige Agent-Antwort für die Reihenfolge. Danach bleiben bestehende Positionen während des Home-Besuchs stabil; neu relevante Sessions kommen unten hinzu. Wie in der Seitenleiste zeigt ein Punkt eine ungelesene Antwort an, sofern kein laufender Agent oder eine offene Anfrage Vorrang hat. Der Status aktualisiert sich weiter. Gelesene Antworten und erledigte Anfragen lassen einen Eintrag nicht sofort verschwinden. Archivierte oder gelöschte Sessions werden entfernt. Stumme Antworten mit `silence` zählen nicht als neue Antwort; Fehler bleiben sichtbar.

Die Seitenleiste bleibt nach deiner letzten Nachricht sortiert, neueste zuerst; angepinnte Sessions stehen oben. Bei leeren Sessions zählt der Erstellungszeitpunkt. Status und Ungelesen-Markierungen bleiben überall aktuell.

Beim Zurückkehren zu Home wird die Auswahl neu geladen und einmal sortiert angezeigt. Bis die Session- und Anfragestatus geladen sind, erscheint eine Ladeanzeige statt einer alten Liste, die anschließend umspringt.

### Session in ein anderes Projekt verschieben

Wähle im Sessionmenü **Verschieben** und dann das Zielprojekt. Über **Neues Projekt anlegen** kannst du stattdessen einen Namen eingeben und mit **Anlegen und verschieben** beides in einem Schritt erledigen. **Ohne Projekt** löst die bisherige Zuordnung.

Für bestehende Zielprojekte ist **Projektvorgaben übernehmen** vorausgewählt. Damit kann die Session ihre Vorlage, ihren Computer und ihren Arbeitsbereich wechseln. Ein bisheriger Worktree bleibt unverändert; Änderungen werden nicht in den Ziel-Worktree übertragen. Entferne den Haken, um die bisherigen Session-Einstellungen zu behalten. Anweisungen des Zielprojekts gelten unabhängig davon.

### Session-Tabs

Aktiviere **Einstellungen > Allgemein > Grundeinstellungen > Session-Tab-Leiste anzeigen**, wenn du mehrere Unterhaltungen als Tabs offen halten möchtest. Unter **Position der Session-Tab-Leiste** wählst du **Oben** oder **Unten** am gemeinsamen Chat-/Control-Center-Bereich; die Auswahl wird für dein Konto gespeichert, Vorgabe ist **Unten**. Die Leiste erscheint ab Tabletbreite (600 Pixel); auf dem Handy bleibt sie ausgeblendet. Standardmäßig ist sie ausgeschaltet.

Mit **+** öffnest du die Projektauswahl. Drücke **Enter**, um einen Entwurf im Projekt der aktuellen Session zu öffnen. Hat die Session kein Projekt, ist **Ohne Projekt** vorausgewählt. Ein vorhandener Entwurf bleibt erhalten.

Für ein anderes Projekt tippst du direkt den Namen oder das Projektkürzel ein. Der erste Treffer ist markiert. Wähle mit **↑** oder **↓** und bestätige mit **Enter** oder klicke direkt auf einen Eintrag. **Esc** schließt die Auswahl ohne Änderung. Nach **Ohne Projekt** und dem aktuellen Projekt stehen die zuletzt genutzten Projekte oben, die übrigen folgen alphabetisch. Auch nach dem Schließen eines Tabs merkt sich der Browser die letzte Nutzung für dein Konto.

Ein einfacher Klick auf eine Session öffnet einen kursiven Vorschau-Tab und ersetzt die vorherige Vorschau. Mit Doppelklick auf die Session oder den Tab, über **In neuem Tab öffnen** im Sessionmenü oder ab der ersten Texteingabe bzw. einem Anhang bleibt der Tab erhalten. Bereits geöffnete Sessions werden nicht doppelt angelegt. Inhalt und Reihenfolge der Leiste einschließlich der Vorschau werden für dein Konto geräteübergreifend gespeichert und beim Öffnen bzw. Zurückkehren ins Fenster geladen. Bei gleichzeitigen Änderungen gilt die zuletzt gespeicherte Liste. Entwurfstexte und Anhänge werden dabei nicht übertragen.

Wähle in den Grundeinstellungen unter **Session-Tabs sortieren** zwischen **Nach Projekt** (Standard) und **Nach Hinzufügen**. Nach Projekt stehen Sessions ohne Projekt zuerst, danach folgen die Projekte in der Reihenfolge der Seitenleiste. Verschiebe Tabs innerhalb desselben Projekts oder unter den Tabs ohne Projekt per Ziehen, **Alt+Pfeil links/rechts** oder über das Kontextmenü (Rechtsklick oder langes Drücken). Eine verschobene Vorschau bleibt als eigener Tab erhalten. Nach Hinzufügen erscheinen neue Tabs rechts, und die Reihenfolge ändert sich beim Wechseln zwischen Tabs nicht. In diesem Modus kannst du Tabs nicht manuell verschieben. Mit × entfernte Tabs bleiben auch nach Neuladen geschlossen.

Über das Kontextmenü eines Tabs kannst du eine gespeicherte Session auch anheften, umbenennen, in ein anderes Projekt verschieben, archivieren oder löschen.

Schließe einen Tab mit **×** oder per Mittelklick. Bei Mausbedienung erscheint **×** auf inaktiven Tabs, sobald du den Mauszeiger darüber bewegst oder den Tab per Tastatur fokussierst. Wähle im Kontextmenü oder unten in der Projektauswahl unter **+** den Eintrag **Geschlossenen Tab wieder öffnen**. So holst du den zuletzt geschlossenen Tab zurück, solange du die Chatseite nicht verlässt oder neu lädst.

Das Schließen eines Tabs beendet keinen Lauf und löscht weder Session noch Entwurf. Textentwürfe werden pro Benutzer und Session browserlokal gespeichert; ungesendete Anhänge bleiben beim Wechsel oder Tab-Schließen im Arbeitsspeicher, nicht über ein Neuladen hinweg.

Eine Akzentlinie an der Kante zum Chat markiert den aktiven Tab. Das pulsierende Viereck zeigt an, dass der Agent arbeitet. Der blaue Punkt steht für eine ungelesene Antwort, das gelbe Fragezeichen für eine Rückfrage und das gelbe Klemmbrett für eine ausstehende Freigabe. Bei ungelesenen Antworten oder offenen Anfragen ist der Titel fett. Bei Projekt-Sessions steht das farbige Projektkürzel links vor dem Titel. Wenn du mit der Maus über den Tab fährst, siehst du den vollständigen Sessiontitel und Projektnamen.

Die Tabs sind gleich breit. Reicht der Platz nicht für alle, bleiben der aktive und die zuletzt genutzten Tabs sichtbar. Klicke rechts auf die Zahl der ausgeblendeten Tabs (z. B. **3 ⌄**), um aus allen offenen Tabs zu wählen. Ein gelber Punkt an der Zahl weist auf eine offene Anfrage in einem ausgeblendeten Tab hin, ein blauer auf eine ungelesene Antwort.

Standardmäßig bleiben bis zu 10 Session-Tabs offen. Unter **Maximal offene Session-Tabs** in den Grundeinstellungen kannst du 1 bis 20 einstellen. Beim Öffnen eines neuen Tabs machen bei Bedarf die am längsten nicht genutzten Tabs Platz. Wenn du das Limit senkst, bleiben die Tabs bis zum nächsten Öffnen eines neuen Tabs offen. Ein kleineres Fenster schließt keine Tabs. Ist die Leiste beim Neuladen voll, öffnet sich die Session aus der URL ohne eigenen Tab, falls sie nicht schon in der Leiste steht.

### Suche

Die Suche findet eigene Projekte, Sessions und Nachrichten ab zwei Zeichen. **Strg+F** bzw. **Cmd+F** öffnet die Anwendungssuche; ist sie bereits offen, bleibt die Browsersuche verfügbar. Ohne Embedding-Dienst funktioniert die lexikalische Suche weiter. Suchergebnisse öffnen den passenden Gesprächskontext.

### Archiv

Über das Menü einer Session oder eines Projekts archivierst du Unterhaltungen. **Archiv** ermöglicht Lesen und Wiederherstellen. Ein archiviertes Projekt archiviert seine Sessions wirksam mit; einzeln archivierte Sessions bleiben nach der Projektwiederherstellung archiviert. Neue Aufträge benötigen die Wiederherstellung, bestehende Arbeit darf noch enden. Mehr zu Zeitplänen unter [Automationen](automationen.md).

### Papierkorb

Aktiviere unter **Einstellungen > Allgemein > Grundeinstellungen** bei Bedarf **Papierkorb verwenden** und lege die **Aufbewahrung in Tagen** fest (1–3650, Vorgabe 30). Standardmäßig ist der Papierkorb aus. Änderungen gelten nur für künftige Löschvorgänge; Deaktivieren leert ihn nicht und ändert keine bestehenden Fristen.

Wähle im Löschdialog **In den Papierkorb**, um den Eintrag wiederherstellbar zu entfernen. Mit **Sofort löschen** überspringst du den Papierkorb. Beim Verschieben bleiben Session-Dateien und Automationen erhalten; Unterhaltungen sind nicht lesbar und neue Aufträge gesperrt. Ein [ausdrücklich zur Entfernung ausgewählter Worktree](git-und-worktrees.md#worktree-entfernen) wird trotzdem sofort entfernt. Unter **Papierkorb** siehst du Projekte und einzeln gelöschte Sessions mit ihrer Wiederherstellungsfrist. Klappe ein Projekt auf, um die enthaltenen Sessions zu sehen. Zuvor einzeln gelöschte Sessions behalten ihre Frist und können dort einzeln endgültig gelöscht werden. Der Archivstatus bleibt unverändert. Im Archiv öffnest du Sessions direkt per Klick auf die Zeile und kannst sie über das Aktionsmenü löschen.

Das [Browserprofil](browser.md#browserdaten-loschen) bleibt im Papierkorb erhalten und wird erst beim endgültigen Löschen zur Bereinigung vorgemerkt. Die optionale Worktree-Entfernung ist davon unabhängig.

!!! warning "Endgültiges Löschen ist unwiderruflich"
    Ohne aktivierten Papierkorb oder mit **Sofort löschen** werden Inhalte dauerhaft gelöscht. Beachte dabei die zusätzlichen Hinweise zu abhängigen Automationen und einer optionalen Worktree-Entfernung. Nach Ablauf der angezeigten Frist ist keine Wiederherstellung mehr möglich; endgültiges Löschen bleibt verfügbar. Auch bei ausgeschaltetem Papierkorb erreichst du vorhandene Einträge weiterhin über die Seitenleiste.

## Verwaltungslisten

In den Listen für Skills, Agenten, Provider, Modelle, Integrationen und MCP-Server steht der Ein-/Ausschalter rechts, getrennt von den Aktionen. Eine Hauptaktion ist direkt erreichbar; weitere Aktionen wie Testen, Aktualisieren oder Löschen findest du im Drei-Punkte-Menü. Auf schmalen Bildschirmen steht diese Bediengruppe unter dem Text. Beschriftete Schalter behalten ihre Bedeutung: **Erlaubt** steuert eine Anbieterfreigabe, **Verfügbar** die Tool-Verfügbarkeit. Administratorrechte vergibst du über die Gruppe **Admin**. Benutzerkonten aktivierst oder deaktivierst du im zugehörigen Drei-Punkte-Menü.

## Control Center

Die schwebende Schaltfläche öffnet das Control Center. **Session** ist der feste Einstellungsbereich. Neue Sessions haben außerdem die App [**Dateien**](dateien-und-arbeitsordner.md) für Ablage und Computer. **Automationen**, **Terminal**, **Browser** und andere verfügbare Apps fügst du über den Launcher hinzu. Sessiongebundene Apps können einen Entwurf als leere Session speichern.

Apps lassen sich umordnen und aus der Session entfernen. Eine Automation läuft danach weiter. **Browser aus Session entfernen** ist eine Ausnahme: Nach Rückfrage werden die [Browserdaten auf dem ausgewählten Computer](browser.md#browserdaten-loschen) gelöscht. Das Zuklappen des Panels erhält Tabs und Dateientwürfe und beendet den Browser nicht. Beim Schließen einer Datei mit ungespeicherten Änderungen erscheint eine Rückfrage. Der feste Sessionbereich kann nicht entfernt werden.

Der aktive Tab bleibt sichtbar und ist blau unterstrichen. Reicht der Platz nicht für alle Tabs, wähle die Zahl der ausgeblendeten Tabs mit dem Pfeil nach unten (z. B. **3 ⌄**). Die Liste zeigt alle offenen Apps und Dateien mit vollständigem Namen. Ein Häkchen markiert den aktiven Tab. Über **+** fügst du eine weitere verfügbare App hinzu.

Reihenfolge, Dateiziele und Ansichten werden je Session gespeichert, Editorentwürfe bleiben im Browser-Arbeitsspeicher. Der Öffnungszustand gilt dagegen gemeinsam für alle Sessions und wird für dein Konto geräteübergreifend gespeichert. Ab 1024 Pixeln stellt MatoLoop diese Sichtbarkeit im geteilten Layout wieder her. Der Vollbilddialog auf kleineren Bildschirmen startet geschlossen und muss ausdrücklich geöffnet werden; sein Öffnen und Schließen verändert die gespeicherte Sichtbarkeit nicht.

### Benachrichtigungen

Kurze App-Meldungen (Toasts) erscheinen auf schmalen Bildschirmen oben mittig unter der Kopfzeile, auf breiten Bildschirmen unten rechts. Das gilt auch bei geöffnetem Control Center. Schließe einen Toast mit **Meldung schließen** (`×`) oder wische ihn auf einem Touchscreen nach links oder rechts weg. Verbindungs- und Update-Hinweise bleiben unten rechts. Beim Update-Hinweis entspricht `×` der Option **Später**; die automatische Verbindungsprüfung läuft auch nach dem Schließen des Verbindungshinweises weiter.

Bei einem Ausfall zeigt **Verbindung unterbrochen** den Zustand für die gesamte App. Bereits geladene Listen bleiben sichtbar. Fehlen Daten, die du zum Weiterarbeiten brauchst, versuche es direkt im betroffenen Bereich erneut.

Bei längeren Aktionen zeigt eine App-Meldung den Fortschritt an, zum Beispiel wenn du eine Session verschiebst, einen Skill importierst, den Git-Arbeitsbereich wechselst oder Provider-Modelle manuell aktualisierst. Ist eine Bestätigung nötig, erscheint sie zuerst. Beim automatischen Aktualisieren der Modelle bleibt der Ladebalken direkt am Provider.

Ein Punkt an der Glocke oder der schwebenden Control-Center-Schaltfläche zeigt ungelesene Hinweise an. Die genaue Anzahl steht in der chronologischen Liste unter **Benachrichtigungen**. Die schwebende Schaltfläche öffnet bei ungelesenen Hinweisen direkt diese Liste, sonst die zuletzt verwendete App.

Wähle unter **Einstellungen > Allgemein > Grundeinstellungen > Benachrichtigungen > In-App-Benachrichtigungen** zwischen **Aus** (Standard), **Nur Desktop** und **Desktop und Mobilgeräte**. Klicke auf **Speichern**. Die Auswahl gilt für dein Konto. Push, Ton und die Glocke bleiben unabhängig davon.

- Im aktiven Fenster siehst du unten rechts bis zu drei Karten aus anderen Chats. Weitere Karten kannst du aufklappen. Mehrere Antworten aus einem Chat erscheinen mit Anzahl und neuester Vorschau. Für den geöffneten Chat erscheint keine Karte, auch wenn du im Verlauf nach oben scrollst. Dadurch werden neue Nachrichten nicht automatisch als gelesen markiert.
- Mit **Antworten** öffnest du das Eingabefeld, mit **Beantworten** die Rückfrage. Beim Einklappen bleibt deine Eingabe erhalten. Wechselst du in den Chat, übernimmt er deine ungesendete Antwort als Entwurf. Ist dort schon ein Entwurf vorhanden oder wurde der Versand nicht bestätigt, kannst du den Text stattdessen kopieren.
- Bei Freigaben siehst du die Aktion und, falls vorhanden, die Begründung des Agenten. Prüfe vor dem Erlauben unter **Details anzeigen** den vollständigen Befehl, die Argumente oder die Änderungen, sofern verfügbar. Über den Pfeil neben der Freigabe wählst du die Gültigkeit, wenn mehrere Möglichkeiten bestehen.
- Tippe auf den Titel, um zum Chat zu wechseln. Das **×** blendet nur die Karte aus. Sobald du eine Freigabe erteilst, eine Rückfrage beantwortest oder eine Anfrage ablehnst, verschwindet auch der zugehörige Hinweis im Benachrichtigungscenter.
- Die **Anzeigedauer** beträgt standardmäßig 30 Sekunden. Der Timer pausiert, wenn die Karte nicht sichtbar ist, du den Mauszeiger oder Fokus darauf hältst, Details öffnest oder eine Antwort bearbeitest. Danach läuft die Restzeit weiter. Mit **Unbegrenzt** schaltest du ihn aus. **Offene Anfragen eingeblendet lassen** ist voreingestellt. Auch dann verschwindet die Karte, wenn du den Hinweis auf einem anderen Gerät liest. Die Anfrage selbst bleibt bis zur Entscheidung offen.

Schalte den **Benachrichtigungston** über das Lautsprechersymbol oben im Benachrichtigungscenter ein, um einen kurzen Ton für neue Hinweise zu hören. Die Einstellung bleibt in diesem Browser bzw. in der installierten Web-App gespeichert. Nach dem Neuladen kann der Browser den Ton bis zur ersten Interaktion blockieren. Ist MatoLoop geschlossen oder im Hintergrund, steuern Browser und Betriebssystem den Ton für Web Push.

Hinweise auf Freigaben und Rückfragen öffnen den zugehörigen Chat. Neue [Memory-Vorschläge](memory-und-dreaming.md#anderungsrichtlinien) prüfst du unter **Assistent**; ältere bleiben in ihrer bisherigen Quell-Session erreichbar. Normale Antworten und Laufzeitfehler erzeugen ebenfalls Hinweise, wenn du den Chat nicht gerade aktiv vor dir hast. Antwort- und Sessionanfrage-Hinweise verschwinden nach dem Lesen; andere Hinweise können einen gelesenen Verlauf behalten. Lesen oder Löschen entscheidet niemals die zugrunde liegende Anfrage.

Wenn du eine Session löschst, werden auch alle mit ihr verknüpften Benachrichtigungen gelöscht. Hinweise ohne Sessionbezug bleiben erhalten.

Mit `notify` erstellt der Agent höchstens einen gezielten Hinweis pro Lauf. Weitere Aufrufe korrigieren dessen Titel, Inhalt und Priorität; einen von dir gelöschten Hinweis erzeugen sie nicht erneut. Normale Hinweise bleiben unverändert; Warnungen tragen ⚠️, dringende Hinweise 🚨 vor dem Titel. Die Priorität ändert keine Ruhezeiten oder Zustellregeln. Korrekturen behalten den Gelesen-Status und aktualisieren vorhandene Push-Hinweise still, soweit Browser und Betriebssystem das unterstützen. Bereits gesehene Inhalte lassen sich nicht zurücknehmen.

Session-Freigaben verwaltest du unter **Session > Session-Freigaben**. Computer und Arbeitsverzeichnis haben eigene Auswahlfelder im Sessionbereich.

## Desktop-App verbinden

Öffne MatoLoop Desktop und gib die HTTPS-Adresse deiner Instanz ohne Unterpfad ein. Die installierte App enthält die Oberfläche und verbindet sich für deine Daten mit dem Server. Beim Wechsel vom früheren Testpaket musst du dich erneut anmelden.

Ist die Anmeldung mit Microsoft eingerichtet, öffnet **Mit Microsoft 365 anmelden** ein eigenes Anmeldefenster. Nach der Anmeldung schließt es sich und MatoLoop ist angemeldet. Schließt du das Fenster vorher, bricht die Anmeldung ab. Das gilt auch für **Microsoft 365 verknüpfen** und **Anmeldung testen**. Das Fenster merkt sich keine Microsoft-Anmeldung, Microsoft fragt also jedes Mal nach deinen Zugangsdaten. Verlangt deine Organisation für die Anmeldung ein verwaltetes oder konformes Gerät, melde dich im Browser an.

Mit **MatoLoop > Server wechseln …** kannst du eine andere Instanz wählen. Das meldet dich bei der bisherigen Instanz nicht ab. Melde dich auf gemeinsam genutzten Computern vorher ab.

Nach der Anmeldung kannst du den lokalen Agent einrichten oder den Schritt überspringen. Über **MatoLoop > Lokalen Agent einrichten …** holst du ihn nach. Prüfe Server und Konto vor der Bestätigung: Der Agent kann unter deinem Benutzerkonto Dateien bearbeiten und Befehle ausführen. Die App legt den Computer an und koppelt ihn automatisch. Unter Linux kann sich ein Terminal für die Dienstinstallation öffnen. Bestehende Kopplungen bleiben erhalten. Prüfe anschließend unter **Einstellungen > Computer > Geräte**, ob der Computer verbunden ist.

Aktiviere unter **Control Center > Benachrichtigungen** die **Desktop-Benachrichtigungen**. Wenn du in einer anderen App arbeitest oder MatoLoop minimiert ist, zeigt dir die laufende, verbundene Desktop-App neue Hinweise lokal an. Sie wartet nicht auf die fünfminütige Push-Pause. Inhalte können auf dem Sperrbildschirm erscheinen. Bei aktivem MatoLoop-Fenster oder nach dem Beenden erscheinen keine neuen Desktop-Mitteilungen. Push auf anderen Geräten bleibt unabhängig davon.

Erweitere die Systemmitteilung für Direktaktionen. Fahre auf dem Mac mit dem Mauszeiger über die Mitteilung und öffne das Aktionsmenü. Ein Klick auf den Text öffnet dagegen den Chat. Je nach System kannst du direkt antworten, **Ja** oder **Nein** oder eine nummerierte Option wählen.

**Freigaben gelten sofort für die gesamte Anfrage**, auch wenn die Vorschau gekürzt ist oder vertrauliche Details ausblendet. Du kannst direkt entscheiden oder den Chat öffnen, um die Details zu prüfen oder den Umfang zu ändern. Ist eine Aktion nach 15 Minuten abgelaufen oder nicht bestätigt, prüfe zuerst den aktuellen Stand in der App.

Der Schalter speichert deine Wahl für dieses Konto. macOS fragt beim Aktivieren nach der Freigabe, falls noch keine Entscheidung vorliegt. Steht die Freigabe noch aus, wähle **Berechtigung anfragen**. Bei einer Sperre kannst du auf dem Mac und unter Windows **Systemeinstellungen öffnen**. Unter Linux kann die App den Dienst prüfen, aber nicht die Bannerfreigabe deiner Desktop-Umgebung.

Mit **Testbenachrichtigung senden** prüfst du die Anzeige ohne Wartezeit und ohne Chat-Inhalte. Die Übergabe ans System garantiert kein sichtbares Banner: Prüfe bei Bedarf auch den Fokusmodus oder „Nicht stören“.

Beim Start einer Sprachnachricht oder des Sprachmodus fragt macOS nach dem Mikrofonzugriff, falls du noch nicht entschieden hast. Ändere die Freigabe bei Bedarf unter **Systemeinstellungen > Datenschutz & Sicherheit > Mikrofon**. Für eingebettete Webseiten gilt sie nicht.

Mit dem Symbol im Infobereich kannst du das geschlossene Fenster wieder öffnen. **Bei Anmeldung starten** schaltet den Autostart der installierten App um. **Beenden** beendet die App und ihre [lokalen Browser-Tabs](browser.md#desktop-ansicht), nicht den Agent-Dienst. Die App bietet [Updates passend zur Instanz](aktualisierung.md#weboberflache-neu-laden) an. Ein Serverwechsel installiert weder eine ältere Version noch automatisch einen Entwicklungsstand.

Auf dem Mac öffnet **⌘ N** einen neuen Chat, **⌘ ,** die Einstellungen und **⌘ B** die Seitenleiste oder blendet sie aus. Das Menü **Tabs** zeigt die Namen der offenen Sessions und markiert die aktive. **⌘ 1–9** wählt die ersten neun Einträge, **⌘ W** schließt den aktiven Tab. Im integrierten Browser gelten diese Tab-Befehle für Webseiten statt für Sessions. Mit **⌘ ⇧ W** schließt du das Fenster. Die App merkt sich seine Position und Größe. Die Zahl im Dock entspricht den ungelesenen Benachrichtigungen, auch wenn Vorschauen ausgeschaltet sind.

## App und Push verwenden

Die Produktionsanwendung lässt sich über deinen Browser als Web-App installieren. Verwende vertrauenswürdiges HTTPS. Für Push muss ein Administrator zuerst [die Instanz einrichten](betrieb-und-datensicherung.md#app-und-push-benachrichtigungen). Aktiviere anschließend Push pro Browser oder installierter App im Benachrichtigungsbereich. Auf iOS/iPadOS benötigst du mindestens Version 16.4 und die Installation über **Zum Home-Bildschirm**.

**Am Rechner:** Bis fünf Minuten nach deiner letzten Aktivität in MatoLoop am Desktop oder im Browser pausieren Web Push und sichtbare Apple-Mitteilungen. Ein Fensterwechsel beendet die Pause nicht. Erkennt die Desktop-App eine Bildschirmsperre oder den Ruhezustand, meldet sie sich früher ab. Andere aktive Fenster behalten ihre eigene Pause. MatoLoop erfasst keine Eingaben in anderen Apps.

**In der nativen iOS-App:** Wechselst du in eine andere App oder sperrst du das Gerät, endet die Pause des iPhones. Erreicht diese Meldung den Server nicht, läuft sie spätestens zehn Sekunden nach dem letzten Aktivitätssignal aus. Hast du den Auftrag in der iOS-App gestartet, verzögert die Arbeit in einem anderen Chat am Rechner die Apple-Mitteilung zu diesem Lauf nicht. Im Vordergrund gibt es keine zusätzlichen Push-Banner oder Töne. [Antworten auf Siri-Anfragen](#matoloop-mit-siri-und-kurzbefehlen-nutzen) gehen weiterhin direkt an das anfragende Gerät.

**Wenn die Pause endet:** Alte Antworten bleiben in MatoLoop und werden nicht nachträglich als Push verschickt. An noch offene Freigaben und Rückfragen erinnern dich die iOS-App und Web Push einzeln. Tippe auf die Mitteilung, um die zugehörige Anfrage zu öffnen. Ist der betreffende Chat sichtbar, brauchst du dafür keine zusätzliche Mitteilung.

Die Zustellung per Web Push ist nicht garantiert; die Hinweise in der App bleiben maßgeblich. Offline steht nur die Anwendungshülle bereit, keine Chats, Dateien oder Anmeldedaten.

In der separat über Xcode installierten iOS-App gibst du beim ersten Start die HTTPS-Adresse deiner Instanz ein. Du kannst sie im App-Menü unter **Serververbindung** ändern. Wenn der Server nicht erreichbar ist, kannst du dort die Adresse ändern oder die Verbindung erneut versuchen.

Wenn [deine Instanz Apple Push anbietet](betrieb-und-datensicherung.md#apple-push-fur-die-native-ios-app), aktiviere im **Control Center > Benachrichtigungen** die **Push-Benachrichtigungen** und erlaube Mitteilungen in iOS. Tippe auf eine Mitteilung, um ihr Ziel zu öffnen.

Liest du eine Antwort oder erledigst du eine Anfrage auf einem anderen Gerät, entfernt die App die Mitteilung beim nächsten erfolgreichen Abgleich. Bei gesperrtem Gerät oder im Hintergrund kann sich das verzögern. Öffne MatoLoop auf dem entsperrten Gerät mit Verbindung zum Server, um den Abgleich direkt anzustoßen. Eine Sammelmitteilung bleibt, solange noch ein Eintrag darin offen ist.

Verschlüsselte Vorschauen und passende Direktaktionen gehören automatisch dazu, auch bei bereits aktivem Push. Kann dein Gerät die Vorschau nicht entschlüsseln, bleibt der Hinweis neutral. Nach der Entschlüsselung können andere Personen Chat-Titel und Texte auf deinem Sperrbildschirm oder deiner Apple Watch sehen. Wähle in den iOS-Mitteilungseinstellungen für Vorschauen am besten **Wenn entsperrt**.

Halte eine Mitteilung gedrückt. Die verfügbaren Aktionen hängen vom Inhalt ab:

- Antworte auf die letzte abgeschlossene Chatantwort oder markiere die Hinweise als gelesen. Deine Chatantwort startet einen neuen Auftrag. Eine einzelne Rückfrage beantwortest du per Texteingabe, mit **Ja** oder **Nein** oder über die Nummer einer von bis zu drei Optionen. Ist die Vorschau zu kurz, fehlen Optionen oder sind mehrere Antworten nötig, tippe auf die Mitteilung und antworte im Chat. Gib in der Mitteilung keine Zugangsdaten ein.
- Bei Freigaben siehst du die für diese Anfrage verfügbaren Entscheidungen, etwa **Für diesen Lauf erlauben**, **Für diese Session erlauben** oder **Ablehnen**. Memory-Vorschläge kannst du **Genehmigen** oder ablehnen. **Deine Entscheidung gilt ohne weitere Bestätigung für die gesamte Anfrage**, auch bei gekürzter oder geschützter Vorschau. Mit **Details prüfen** öffnest du die Anfrage, etwa um sie zu bearbeiten oder einen anderen Umfang zu wählen. Passwörter gibst du separat in der App ein.

Direktaktionen brauchen ein entsperrtes Gerät, eine gültige Anmeldung und eine Verbindung zum Server, zum Beispiel per VPN. Sie verfallen nach 15 Minuten oder bei einer Änderung der Anfrage. Bei unbestätigter Übertragung prüfe zuerst den Chat, bevor du erneut antwortest.

Liest du einen Hinweis oder erledigst du eine Anfrage auf einem anderen Gerät, stößt der Server einen stillen Abgleich an. iOS kann ihn verzögern oder auslassen. Ist dein Gerät gesperrt oder der Server nicht erreichbar, können alte Mitteilungen bis zum nächsten erfolgreichen Abgleich sichtbar bleiben. Öffne MatoLoop mit aktiver Verbindung, um Mitteilungen und Zähler abzugleichen.

!!! warning "Vor einem App-Update speichern"
    Ein von dir bestätigtes App-Update lädt offene Appfenster neu. Ungespeicherte Editorzustände und andere Eingaben im Arbeitsspeicher können verloren gehen.

### Dateien und Bilder auf iPhone oder iPad sichern

Tippe bei einer Chat-Datei oder in der Bildansicht auf **Herunterladen** und wähle den Speicherort in der Dateien-App. Möchtest du ein Bild stattdessen in deiner Fotomediathek ablegen, wähle im Kontextmenü **In Fotos sichern**. Erlaube MatoLoop bei Nachfrage, Fotos hinzuzufügen.

### Aus anderen Apps direkt in einen Chat teilen

Öffne nach dem Update zuerst die iOS-App mit Verbindung zu deiner Instanz und melde dich bei Bedarf an.

1. Wähle zum Beispiel in Safari, Fotos oder Dateien **Teilen > MatoLoop**.
2. Prüfe Konto, Server und Inhalte. Wähle **Neuer Chat** (optional mit **Projekt**), **Persönlicher Chat** oder **Bestehende Session**. Du kannst nach dem Namen der Session oder des Projekts suchen. Chats mit laufendem Auftrag oder Sprachgespräch erscheinen nicht in der Liste.
3. Ergänze bei Bedarf eine Nachricht und tippe auf **Senden**. Den Inhalt und die Antwort findest du im gewählten Chat. **Abbrechen** speichert keinen Entwurf.

Teile höchstens acht Inhalte und insgesamt 20 MB an Dateien. Die Grenzen deiner Instanz gelten zusätzlich. Ist der Versand unklar, verwende **Erneut senden** im selben Dialog. Öffnest du den Teilen-Dialog neu, ist es eine neue Sendung. Prüfe dann zuerst den Chat, um doppelte Nachrichten zu vermeiden.

### MatoLoop mit Siri und Kurzbefehlen nutzen

Melde dich in der nativen iOS-App an. Dein Gerät muss die Instanz erreichen können, etwa über dein Heimnetz oder VPN. Entsperre es, wenn Siri dich dazu auffordert.

- **„Frag mal MatoLoop“** oder **„Frage MatoLoop“** – warte auf Siris Rückfrage und sag zum Beispiel „Was steht morgen an?“. Siri bestätigt die Annahme, ohne auf die Antwort zu warten. Öffne in der Seitenleiste **Assistent**. Dort stehen Frage und Antwort, nicht in einer neuen Session. Für eine Folgefrage rufst du MatoLoop erneut auf.
- **„Gib MatoLoop eine Aufgabe“** – diktiere den Auftrag. Auch hier bestätigt Siri nur die Annahme. Prüfe bei unklarem Versand zuerst den Chat, um doppelte Aufträge zu vermeiden.
- **„Sprich mit MatoLoop“** oder **„Starte einen Live-Sprachchat mit MatoLoop“** – öffnet für ein [Echtzeit-Sprachgespräch](anhaenge-und-medien.md#echtzeit-sprachgesprache) den persönlichen Chat. Bei WebRTC geht dein Mikrofon-Audio direkt an den eingerichteten Provider. Der Entwurf muss leer sein. Warte auf **Ich höre zu**. Wechselst du während des Starts in eine andere App, musst du das Gespräch danach neu starten. Ist kein passendes Echtzeitmodell verfügbar, kannst du stattdessen eine Frage an den Chat schicken.
- **„Starte einen neuen Chat in MatoLoop“** oder **„Öffne einen Chat in MatoLoop“** – öffnet einen neuen Entwurf oder fragt nach einer vorhandenen Session.

Aktiviere für **Frage an MatoLoop senden** und **Aufgabe übergeben** die **Push-Benachrichtigungen** im **Control Center > Benachrichtigungen**. MatoLoop schickt die Ergebnismitteilung nur an dieses Gerät, auch wenn du am Computer aktiv bist. Ohne gültige Registrierung bleibt das Ergebnis im Chat. Freigaben und Rückfragen folgen weiter den normalen Benachrichtigungsregeln.

Für Ansagen über kompatible AirPods aktiviere in iOS **Einstellungen > Mitteilungen > Mitteilungen ankündigen** für MatoLoop. iOS entscheidet, ob die Mitteilung vorgelesen wird. Für Direktantworten musst du das Gerät entsperren.

Soll ein selbst erstellter Kurzbefehl den Antworttext weiterverarbeiten, verwende **MatoLoop fragen**. Diese Aktion wartet etwa 15 Sekunden und gibt bei einer fertigen Antwort den vollständigen Text zurück. Läuft die Anfrage noch oder ist eine Freigabe oder Eingabe nötig, gibt es keinen Antworttext. Öffne dann den Chat. Bei **MatoLoop fragen** und **Aufgabe übergeben** kannst du auch eine andere **Session** auswählen.

### Bei gesperrtem iPhone weitersprechen

Wähle unter **Einstellungen > Modelle & Nutzung > Standardmodelle > Echtzeit-Sprachmodus** ein internes Echtzeitmodell. Starte das Gespräch wie gewohnt im Chat der iOS-App. Sobald **Ich höre zu** erscheint, kannst du das iPhone sperren oder die App wechseln. **Das Mikrofon bleibt aktiv.** Das Audio geht über deine Instanz an die eingerichtete Spracherkennung. Bei direkten WebRTC-Verbindungen geht es dagegen direkt an den Provider; bleib dafür in der App.

Wenn du Live-Aktivitäten erlaubst, kannst du auf dem Sperrbildschirm oder in der erweiterten Dynamic Island das Mikrofon stummschalten, den Fokus umschalten oder das Gespräch beenden. Im Fokus hörst du keine Hinweise aus anderen Sessions. Stummschalten unterbricht nur die Übertragung deiner Stimme, nicht die Wiedergabe.

Verbinde dein Bluetooth-Headset am besten vor dem Start. Bei einem Anruf, beim Trennen des Headsets oder bei Verbindungsverlust endet das Gespräch. Starte es bei Bedarf neu. Prüfe bei unklarem Versand zuerst den Chat, damit du einen Auftrag nicht doppelt erteilst.

### CarPlay einrichten

Du brauchst ein iPhone mit iOS 26.4 oder neuer und unterwegs eine Verbindung zur Instanz, etwa per VPN. Richte den [Sprachmodus](anhaenge-und-medien.md#echtzeit-sprachgesprache) mit einem internen Sprachstack oder einem externen Echtzeitmodell ein.

**MatoLoop erkennt nicht, wer spricht.** Auch bei gesperrtem iPhone können Mitfahrende private Inhalte aus deinen Chats hören, Aufgaben starten und über alle per Sprache zulässigen Freigaben entscheiden. Für Freigaben gelten die [gleichen Regeln wie am iPhone](anhaenge-und-medien.md#auftrage-und-freigaben-im-externen-realtime-modus).

1. Melde dich vor der Fahrt in der MatoLoop-App auf dem entsperrten iPhone an. Wähle dort unter **Einstellungen > App-Einstellungen > CarPlay** die Option **CarPlay auf diesem Gerät aktivieren**. Bestätige den Hinweis und erlaube den Mikrofonzugriff.
2. Wähle in CarPlay **MatoLoop > Gespräch starten**. Warte auf **Ich höre zu**. Du startest in deinem persönlichen Chat und kannst wie am iPhone andere eigene Chats öffnen, neue anlegen und Arbeiten koordinieren.
3. Wähle **Beenden** oder verlasse den Sprachdialog. Damit beendest du das Gespräch, nicht bereits angenommene Aufträge.

Der Zugang endet spätestens nach sieben Tagen oder bei abgelaufener Anmeldung. Unter **Einstellungen > App-Einstellungen > CarPlay** kannst du ihn jederzeit ausschalten. Ohne Netz wird der Zugang lokal entfernt; der Server kann den Widerruf dann nicht sofort bestätigen.

## Desktop und Mobilgeräte

Zieh auf größeren Bildschirmen den Griff zwischen Chat und Control Center, um den Platz aufzuteilen. Ziehst du über die Mindestbreite hinaus nach links, wird die Chatfläche getönt. Lass los, um den Chat einzuklappen, oder zieh nach rechts zurück, um die Vorschau zu verlassen. Zum Einblenden ziehst du die kleine Lasche am linken Rand nach rechts.

Mit **Chat einklappen** neben dem × nutzt du den gesamten Arbeitsbereich fürs Control Center. **Chat wieder einblenden** stellt die vorherige Aufteilung wieder her. Per Doppelklick auf den Griff (maximiert: die Lasche links) oder auf eine freie Stelle in der Tab-Leiste wechselst du zwischen beiden Ansichten.

Zur geteilten Ansicht kehrst du auch zurück, wenn du zu einer anderen Session, zu Home oder zu einer Nachricht wechselst. Das Control Center bleibt dabei offen. Beim Wechsel zwischen Werkzeugen bleibt es maximiert. Auf schmalen Geräten öffnet das Control Center als Vollbilddialog. Ist die Seitenleiste geschlossen, findest du **Navigation öffnen** in der maximierten Ansicht links in der Tab-Leiste. Außerhalb der maximierten Ansicht schwebt die Taste wie gewohnt über der Seite.

## Heller und dunkler Modus

Das Benutzermenü schaltet den Farbmodus um. Die Dokumentation hat einen eigenen Schalter und berücksichtigt zunächst die Systemeinstellung.

### Darstellung der Instanz

Unter **Administration > Allgemein > Darstellung** änderst du den Namen der Anwendung (bis 80 Zeichen), die Beschreibung (bis 500 Zeichen) und das Logo (PNG, JPEG oder WebP bis 1 MiB). MatoLoop speichert das Logo als quadratisches 512-Pixel-PNG. Speichern und Zurücksetzen wirken auf die Instanz, einschließlich der Anmeldung.

Unter **Administration > Allgemein > Themes** wählst du ein aktiviertes Standardtheme. Der aktuelle Standard kann erst deaktiviert werden, wenn ein anderer gewählt wird. Mit **Theme erstellen** legst du eigene Farbthemes an: Du kannst Name, Primärfarbe, Flächen, Text- und Statusfarben getrennt für **Hell** und **Dunkel** festlegen. Über das Bearbeiten-Symbol passt du ein eigenes Theme später an; das Löschen ist erst nach der Wahl eines anderen Standardthemes möglich. Bis zu 20 eigene Themes werden mit den Instanzeinstellungen gesichert. Eigenes CSS, Schriftarten oder Theme-Uploads unterstützt MatoLoop dafür nicht. Theme, Hell/Dunkel-Modus und Name/Persona des Assistenten sind getrennte Einstellungen. Andere geöffnete Browser laden die neue Darstellung beim nächsten Seitenaufruf.

## Ungespeicherte Änderungen

Ungespeicherte Dateiänderungen lösen vor Verlassen oder Verwerfen eine Rückfrage aus. Panelzuklappen und Tabwechsel erhalten sie. Ein Neuladen kann browserlokale Editorzustände verlieren; speichere wichtige Änderungen. Die Dokumentation öffnet in einem eigenen Tab.
