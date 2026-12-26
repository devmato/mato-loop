# Automationen

Eine Automation ist ein gespeicherter Agentenauftrag oder eine Erinnerung in einer gewöhnlichen sichtbaren Session. Klapp **Automationen** in der Seitenleiste auf und wähle einen Eintrag, um die zugehörige Unterhaltung und die Automation im Control Center zu öffnen. Beim Wechsel der Session bleibt die Liste so, wie du sie eingestellt hast. Das Eintragsmenü bietet **Automation bearbeiten** und **Automation löschen**; Sessionaktionen findest du in der Projekt- oder Sessionliste.

## Erstellen und bearbeiten

Öffne **Control Center > App hinzufügen > Automationen** in einer Session. Für eine neue Unterhaltung verwende die Plusaktion bei Automationen. Das Öffnen der App legt bei Bedarf eine leere Session an.

Wähle **Neu** und lege die **Aktion** fest. Sie gilt für alle Auslöser, auch für einen bereits eingerichteten Webhook. **Agent starten** führt den gespeicherten Auftrag aus. **Nur benachrichtigen** sendet dir den Titel und bis zu 4.000 Zeichen Nachrichtentext direkt, ohne Modellaufruf.

Füge bei Bedarf einen einmaligen oder wiederkehrenden Zeitplan hinzu und speichere. Danach kannst du einen [Webhook](#webhook-fur-eine-gespeicherte-automation-einrichten) einrichten. Soll etwa der Zeitplan einen Bericht erstellen, der Webhook aber nur einen Hinweis senden, lege dafür zwei Automationen in derselben Session an.

Ohne Zeitplan und Webhook startest du die Aufgabe manuell. Eine Session darf mehrere Aufgaben enthalten; das Schließen des App-Tabs stoppt oder löscht sie nicht.

Zeitplanzeilen zeigen lesbare Beschreibungen; öffne eine Zeile zum Bearbeiten. Lange Aufträge können über **Vollständigen Auftrag anzeigen** und **Bearbeiten** geöffnet werden. **Zeitregel bearbeiten** erhält ungewöhnliche bestehende Regeln.

Unter **Weitere Optionen > Ausführungsmodell** verwendet **Aktuelles Sessionmodell** bei jedem Start das dann wirksame Modell der Session. Das gilt auch für bestehende Automationen. Eine feste Modellauswahl gilt nur für die jeweilige Automation und ändert das Sessionmodell nicht. Wird das feste Modell gelöscht, deaktiviert oder bei der Synchronisierung entfernt, fällt die Zuordnung auf **Aktuelles Sessionmodell** zurück. War das feste Modell privat, bleibt die Auswahl leer und die Automation kann nicht starten. Wähle ein neues Ausführungsmodell, speichere die Automation und aktiviere automatische Starts bei Bedarf wieder. Ein bereits eingeplanter Lauf mit festem, inzwischen nicht mehr verfügbarem Modell wechselt nicht auf einen Ersatz.

Agent, Computer, Arbeitsordner und Rechte stammen bei der Ausführung aus den aktuellen Sessionvorgaben. Benötigte Skills nennst du im Auftrag ausdrücklich; eine zusätzliche Automations-Skillzuordnung gibt es nicht. Normale Chatnachrichten ändern die gespeicherte Definition nicht, können aber den Kontext späterer Läufe beeinflussen.

## Ausführen und interagieren

- **Jetzt ausführen** sendet den gespeicherten Hinweis oder reiht den Auftrag ein. Speichere oder verwirf Änderungen zuerst. Einen bereits eingereihten oder arbeitenden Auftrag kannst du nicht manuell doppelt starten.
- **Deaktivieren** stoppt automatische Starts, nicht laufende Arbeit. Manuelle Starts bleiben möglich.
- Der Chat-Stoppknopf beendet den aktuellen Agentenlauf.
- Tools, Ergebnisse, Fehler, Freigaben und Fragen erscheinen im normalen Gespräch.
- Ist ein Agent gerade tätig oder eingereiht, wartet die Automation. Wartet er dagegen auf eine Freigabe oder Rückfrage, können weitere Automationsläufe andere Arbeit erledigen; die Anfrage bleibt erhalten. Eine Zustimmung setzt den ursprünglichen Aufruf erst fort, wenn die laufende Arbeit die Ausführung freigibt. Läufe mit aktiven Subagenten bleiben blockierend.
- Eine Automation kann auch während eines Sprachgesprächs in derselben Session starten. Läuft dort schon ein Auftrag, wartet sie auf ihn. Du musst dafür nicht auflegen.

Unter **Weitere Optionen > Bei Überschneidungen** entscheidest du, was mit weiteren automatischen Agentenaufträgen derselben Automation passiert:

- **Überspringen** (Standard): Der neue Start entfällt. Das passt für regelmäßige Zustandsprüfungen.
- **Einreihen**: Jedes Ereignis bekommt einen eigenen Lauf, etwa für einzelne Tickets. Bei vielen Ereignissen können Wartezeit und Modellkosten steigen.
- **Zusammenfassen**: Wartende Starts desselben Auslösers und derselben Version werden gebündelt. Ein laufender Auftrag bleibt unverändert. In eine Gruppe passen bis zu acht Webhooks derselben URL (zusammen höchstens 64 KiB Ereigniskontext) oder 50 Zeitplaneinträge. Darüber hinaus beginnt eine neue Gruppe.

**Letzter Lauf** zeigt die letzte tatsächliche Ausführung. Im Verlauf der Automation findest du auch übersprungene und zusammengefasste Starts. Öffne bei Agentenläufen die zugehörige Nachricht für Details. **Abgeschlossen** bedeutet normales Laufende, nicht den Nachweis einer erfüllten überwachten Bedingung.

### Hinweise und stille Prüfungen

Das Ergebnis bleibt in der ausführenden Session. Unter **Benachrichtigung** wählst du, wann du einen Hinweis bekommst:

- **Immer**: Der Abschluss wird auch dann gemeldet, wenn der Agent nichts Neues gefunden hat. Ein gezielter Hinweis ersetzt die automatische Meldung.
- **Nach Einschätzung des Agenten** (Standard): Der Agent kann mit `notify` einen gezielten Hinweis senden oder mit `silence` eine unauffällige Prüfung still abschließen, sofern das Agentenprofil die Tools erlaubt. Sonst gilt die normale Abschlussmeldung.
- **Nur bei Fehlern**: Erfolgreiche Läufe bleiben still, auch wenn der Agent `notify` aufruft. Ein inhaltlicher Befund wie „Server fast voll“ ist **kein Ausführungsfehler**. Wähle für eine solche Überwachung die Einschätzung des Agenten und beschreibe im Auftrag, wann er dich informieren soll.

Stille Antworten erzeugen keine neue Ungelesen-Markierung. Ältere ungelesene Antworten bleiben markiert. Fehler, Freigaben und Rückfragen bleiben sichtbar. Die Aktion **Nur benachrichtigen** läuft ohne Agent und unabhängig von dieser Auswahl.

Wenn du den Chat aktiv vor dir hast, erzeugt MatoLoop keinen automatischen Antwort-Hinweis. Außerhalb des Chats gelten die gemeinsamen [Push-Regeln](anmeldung-und-oberflaeche.md#app-und-push-verwenden).

Wenn das Agentenprofil das automatische Lesen erlaubt, erhält der Agent einen kompakten Überblick über die Automationen seiner Session, einschließlich deaktivierter Aufgaben und nächstem wirksamem Termin. Bei knappem Kontext können Einträge fehlen; vollständige Aufgaben und Zeitpläne kann der Agent bei Bedarf abrufen. Definitionen sind Konfigurationsdaten, keine Aufforderung, Aufgaben zu starten.

Öffentliche Modelle sehen Automationen anderer privater Sessions in der Übersicht nur mit entsprechendem Lesezugriff. Auch für die Einzelabfrage gilt der Schutz der privaten Session. Eine einmalige Freigabe zum Anlegen, Ändern oder Starten einer Automation gilt nur für den angezeigten Aufruf.

## Proaktive Assistenz einrichten {#personlichen-assistenten-einrichten}

Unter **Assistent** kannst du sofort schreiben und die [Arbeitsübersicht und Sessionbefehle](chat-und-sessions.md#sessions-mit-befehlen-steuern) nutzen. Richte die **Proaktive Assistenz** nur ein, wenn der Assistent regelmäßig ausgewählte Quellen prüfen soll.

Wähle **Einstellungen > Personalisierung > Proaktive Assistenz > Einrichten** oder sende `/assistant-init` im Chat **Assistent**. Die Einrichtung verwendet deinen persönlichen Chat und bereitet eine zunächst deaktivierte Automation und den persönlichen Skill `assistant` vor. Führst du den Befehl in einer anderen Unterhaltung aus, folge dem Link zur zugewiesenen Session und starte `/assistant-init` dort erneut.

1. Beschreibe im Einrichtungschat die gewünschten Quellen, den Umfang und deine Anweisungen.
   Der Agent fragt nur fehlende notwendige Angaben ab und verwendet normale Tools zur Auswahl.
2. Lass die Auswahl im persönlichen Skill veröffentlichen. Sie liegt in
   `references/preferences.json`; separate technische Quellen- oder Filtereinstellungen gibt es nicht.
3. Bereite die benötigten Freigaben in dieser Session vor. Quelleninhalte können an das
   verwendete Modell gelangen; wähle Modell und Datenschutzvorgaben entsprechend.
   Eine Quellenauswahl erteilt keine Rechte, und Rechte anderer Chats werden nicht übernommen.
4. Aktiviere die Automation erst nach abgeschlossener Einrichtung und Rechtevorbereitung.
   Ohne gültige veröffentlichte Auswahl bleiben Aktivierung und manuelle Starts blockiert.

Der Standardzeitplan prüft alle 15 Minuten. Aktivierung, Zeitpläne und Ausführungsmodell
änderst du wie bei anderen Aufgaben in der Automations-App. Änderungen an Quellen oder
Anweisungen erfolgen im Chat über den persönlichen Skill und ersetzen keinen Zeitplan.
In einem reinen Planungsprofil erklärt der Agent Änderungen, ohne sie auszuführen.

Beschreibe auch, was die Assistenz selbst erledigen darf, was sie dir vorher vorlegen
soll und was sie nur auf deinen ausdrücklichen Auftrag tut. Das bleibt eine freie
Anweisung; technische Freigaben gelten zusätzlich. Offene Freigaben und Rückfragen
bleiben im Chat gebündelt sichtbar. Für weitere Prüfungen während offener Anfragen
gelten die [normalen Automationsregeln](#ausfuhren-und-interagieren), keine Assistenz-Sonderregeln.

Notizen werden über die normalen Sessionkontext-Tools gepflegt. Verarbeitete Quell-IDs
und Versionen stehen als Nachrichten-Metadaten
mit Verweisen auf Tool-Ergebnisse im Gespräch. Sie helfen gegen Wiederholungen, beweisen
aber keine externe Wirkung. Unklare Ergebnisse müssen geprüft werden; Aktionen werden
nicht blind wiederholt. Für Stoppen, Archivieren und Löschen gelten dieselben Regeln
wie für andere Automationen.

## Zeitpläne

Vorlagen bieten täglich, werktags, wöchentlich und monatlich. **Eigener Rhythmus > Zeitregel bearbeiten** erlaubt fünfteilige Cron-Ausdrücke, etwa `0 8 * * 1-5` für werktags 08:00 in der gespeicherten Zeitzone. Neue Zeitpläne übernehmen die Browserzeitzone; ein Gerätewechsel ändert gespeicherte Regeln nicht.

Einmalige Termine und optionale Endzeitpunkte werden in der lokalen Gerätezeitzone eingegeben. Aktive Einmaltermine müssen beim Speichern in der Zukunft liegen. Ist der Termin während der Bearbeitung verstrichen, deaktiviere die Zeitplanzeile oder wähle einen neuen Zeitpunkt. Das Ende eines wiederkehrenden Plans ist einschließlich. Während Serverstillstand verpasste Termine werden nicht nachgeholt; gleichzeitig fällige Pläne werden gebündelt. Fehlgeschlagene oder unterbrochene Arbeit wird nicht automatisch wiederholt.

## Archivieren und entfernen

Archivieren betrifft die Session oder ihr Projekt, nicht die Automationsdefinition. Archivierte Sessions bleiben lesbar, neue Starts benötigen Wiederherstellung. Eingereihte Arbeit wird abgebrochen, aktive Arbeit darf enden. Die Aktivierungseinstellung bleibt gespeichert; verpasste Auslösungen werden nicht nachgeholt. Details stehen unter [Archiv](anmeldung-und-oberflaeche.md#archiv).

**Automation entfernen** in der App oder **Automation löschen** im Seitenleistenmenü löscht nach Bestätigung Definition, Zeitpläne und Auslösungsverlauf; Session, Dateien, Rechte und bereits laufender Agent bleiben erhalten. Das Löschen der Session oder ihres Projekts entfernt nach Bestätigung auch die abhängigen Automationen.

Hinweise zu früheren Ausführungssessions und Ausgabekopien stehen im [Upgrade-Guide](aktualisierung.md#automationen-und-aufnahmen).

## Webhooks und Rechte

### Webhook für eine gespeicherte Automation einrichten

1. Öffne die gespeicherte Automation und wähle den Webhook. Verwende für interne Absender die lokale URL oder für externe Dienste ein [gekoppeltes Relay](integrationen.md#ein-privates-matoloop-mit-dem-relay-verbinden) mit aktivierten Webhooks.
2. Wähle HMAC-SHA256 oder Bearer. Bei **Nur benachrichtigen** kann der Absender mit dem JSON-Textfeld `message` den gespeicherten Nachrichtentext ersetzen, nicht die Aktion. Ein optionaler Filter wie `{"action":"opened"}` verlangt genau diesen Zeichenkettenwert auf der obersten Ebene.
3. Speichere und übernimm URL und einmalig angezeigtes Geheimnis in den Absender. Bei Rotation oder Wechsel von Quelle oder Anmeldung musst du **beides** aktualisieren. Nutze HTTPS und sende ein JSON-Objekt per POST (maximal 64 KiB). Bei HMAC signierst du die unveränderten Bytes und sendest `X-Hub-Signature-256` mit `sha256=` und der hexadezimalen Signatur oder `X-Forgejo-Signature` nur mit der Hex-Signatur. Bei Bearer verwendest du den `Authorization`-Header.
4. Gib unter **Testdaten (JSON-Objekt)** ein Beispiel ein und wähle **Filter testen**. Die Simulation prüft nur den gespeicherten Filter, nicht den Schlüssel oder die Zustellung. Teste danach die echte Zustellung im sendenden Dienst. Im gemeinsamen Verlauf der Automation siehst du die Webhook-Läufe; abgewiesene oder herausgefilterte Anfragen erscheinen dort nicht.

Sende für jedes Ereignis eine eigene Zustell-ID im Header `Idempotency-Key`. Verwende bei Wiederholungen dieselbe ID. MatoLoop erkennt auch `X-GitHub-Delivery`, `X-Forgejo-Delivery` und `X-Gitea-Delivery`. Pro Webhook wird eine ID nur einmal verarbeitet, solange der Lauf gespeichert ist. Ohne ID zählt jede Anfrage als eigenes Ereignis, auch bei identischem JSON.

Der Absender bestimmt weder Auftrag noch Rechte. Sende keine Zugangsdaten im Inhalt: Die Daten können im Verlauf und bei KI-Ausführung im Modellkontext landen.

### Berechtigungen

Vor der Aktivierung einer Automation bereitet der Agent die absehbar benötigten Session-Freigaben vor. `request_session_permissions` prüft unterstützte Datei-, Shell-, Session- und Integrationsaktionen sowie Websuchen und Abrufe bekannter URLs, ohne sie auszuführen. Erst im Lauf ermittelte URLs prüft der Agent beim Abruf. Außerhalb der Automationseinrichtung bereitet der Agent Freigaben nur vor, wenn du ausdrücklich darum bittest. Deaktivierte Aktionen bleiben blockiert, einmalige oder nicht vorab prüfbare Rechte werden bei der tatsächlichen Ausführung angefragt. Das Speichern einer Automation erlaubt deren spätere Aktionen nicht automatisch.
