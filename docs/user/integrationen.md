# Integrationen einrichten

Verbinde hier Kalender, E-Mail und andere Dienste mit MatoLoop. Wähle **Administration** für gemeinsame Verbindungen oder **Einstellungen** für persönliche. Microsoft 365 richtet die Administration einmal global ein; anschließend meldest du dein eigenes Microsoft-Konto an. Computergebundene Integrationen, OpenCode und tbs.Desk sind persönlich. Für [generische MCP-Server](#mcp-server-integrieren) wähle **Integrationen > MCP-Server**.

## Eine Verbindung anlegen und testen

Für eine eigene Verbindung brauchst du das [Gruppenrecht](betrieb-und-datensicherung.md#zugriffe-uber-gruppen-steuern) **Eigene Integrationen verwalten**. Zusätzlich muss der Anbieter unter **Administration > Integrationen > Einstellungen** für persönliche Verbindungen verfügbar sein. Für eigene MCP-Server gilt stattdessen ein [separates Gruppenrecht](#mcp-server-integrieren).

1. Öffne im passenden Bereich **Integrationen > Verbindungen > Integration hinzufügen**.
2. Wähle Typ, Anbieter und Name, dann **Weiter**.
3. Ergänze die in der folgenden Übersicht genannten Angaben und wähle **Speichern**. Erst jetzt wird die Verbindung angelegt.
4. Wähle **Verbindung testen**. Der Test verwendet die gespeicherten Werte; speichere Änderungen daher vorher. [Microsoft 365 testest du in deinen persönlichen Einstellungen](#microsoft-365-postfach-lesen), nicht in der Administration.
5. Prüfe **Berechtigungen** und die Verfügbarkeit für das gewünschte Agentenprofil.

Der Stift in der Liste öffnet dieselbe Seite zum Bearbeiten. Leere Credential-Felder behalten gespeicherte Zugangsdaten. **Speichern** übernimmt den aktiven Tab. Tabwechsel erhalten Entwürfe; beim Verlassen kannst du sie verwerfen.

Zugangsdaten werden verschlüsselt gespeichert und nicht wieder im Klartext angezeigt. Verwende HTTPS außerhalb eines ausdrücklich vertrauenswürdigen Netzes; einige Anbieter verlangen es grundsätzlich.

## Benötigte Angaben

| Dienst | Verbindung | Zugang |
| --- | --- | --- |
| CalDAV | HTTPS-Serveradresse | Benutzername und Passwort/App-Passwort |
| IMAP/SMTP | Beide Server, TLS-Modus und fester Absender | Benutzername und Passwort/App-Passwort; kein unverschlüsselter Betrieb |
| Microsoft 365 | Mandanten-ID und Anwendungs-ID einer Entra-App | Gerätecode oder Browser-Anmeldung mit Client-Secret; [Postfach verbinden](#microsoft-365-postfach-lesen) |
| Mealie | Basis-URL ohne `/api` | Langlebiger API-Token aus dem Mealie-Benutzerprofil |
| Paperless-ngx | Basis-URL ohne `/api` | API-Token eines Kontos mit den benötigten Dokumentrechten |
| BookStack | HTTPS-Serveradresse | Token-ID und Token-Secret aus dem Benutzerprofil |
| Arcane | Manager-URL | API-Schlüssel mit passenden Umgebungsrechten |
| SonoBin | HTTPS-Basis-URL; `/mcp/` wird abgeleitet | Persönlicher Bearer-Token aus den Kontoeinstellungen |
| tbs.Desk | Basis-URL | Benutzername und Passwort |
| OpenCode | Basis-URL | Benutzername und optionales Passwort |
| OpenSCAD | Eigener verbundener Linux-Computer | Geprüfter Binary-Pfad über **Erkennen** |
| Browser | Eigener verbundener Linux-, Windows- oder Apple-Silicon-Mac | [Browser einrichten](browser.md#browser-einrichten) |
| SearXNG | Globale Serveradresse mit aktivierter JSON-Schnittstelle | Je nach Server |
| Microsoft Web IQ | Je eine globale Verbindung unter **Websuche** und **Webabruf**, feste Microsoft-API | Je Verbindung ein API-Schlüssel einer freigeschalteten Web-IQ-App; [Einrichtung und Kosten](webrecherche-und-quellen.md#microsoft-web-iq-einrichten) |
| Jina Reader | Globale Reader-Basis-URL | Optionaler API-Schlüssel; [Webabrufe konfigurieren](webrecherche-und-quellen.md#webabrufe-konfigurieren) |

## Rechte und Profilverfügbarkeit

Unter **Einstellungen > Agenten > Integrationsübersicht** siehst du, welche Verbindungen für deine Agentenprofile verfügbar sind.

Unter **Administration > Agenten > Rechteübersicht** vergleichst du die gespeicherten Vorgaben für aktive globale Profile. Wähle bei Bedarf eine **Gruppe** und bei aktiver Modelltrennung **Privat** oder **Öffentlich**. Die Matrix zeigt nur freigegebene Profile. Ein Schloss kennzeichnet eine Gruppensperre. Klappe **Integrationen** oder **Eingebaute Tools** auf und öffne das Infosymbol, um die Regeln für einzelne Aktionen zu sehen.

Bei einer verfügbaren Verbindung bedeutet **Aktiv**, dass keine der angezeigten Aktionen deaktiviert ist. Sind einzelne Aktionen gesperrt, zeigt die Übersicht **Eingeschränkt**, bei allen **Deaktiviert**. **Nachfragen** zählt nicht als Sperre. Der Aktiv-Zähler schließt eingeschränkte Verbindungen ein.

Persönliche Einstellungen, Ressourcenrechte, Anmeldungen und die konkrete Sitzung berücksichtigt die Gruppenvorschau nicht. Das Statussymbol führt zur zuständigen Einstellung. Änderungen an einem globalen Profil oder einer Verbindung können auch andere Gruppen betreffen.

Für persönliche Regeln brauchst du das Gruppenrecht **Tool-Regeln anpassen**. Im Tab **Berechtigungen** wählst du **Standard für diese Integration** oder ein Agentenprofil. **Eigene Regel hinzufügen** legt eine Abweichung für eine Aktion oder Ressource an. **Übernehmen** aktualisiert das Formular, **Speichern** die Verbindung. Entfernen einer Regel stellt die Vererbung wieder her.

Ohne eigene Regel gilt das [Freigabeverhalten](tools-und-integrationen.md#globale-tool-vorgaben-anwenden). Eigene Verbindungs-, Profil- und Ressourcenregeln können davon abweichen. Globale Aktionsregeln für eingebaute Tools sind keine zusätzliche Obergrenze für Integrationen. Die Rechte des Dienstkontos gelten immer zusätzlich.

Ressourcen wie Kalender oder Bücher lassen sich ein- und ausschalten, ohne ihre Regeln zu löschen. Profilabweichungen gehen dem gleichen Verbindungswert vor; Ressourcenrechte sind spezieller als allgemeine Aktionsrechte. Zum Anpassen einer nur geerbten Ressource wähle **Eigene Regel hinzufügen**, die Ressource und **Verfügbarkeit**.

Die allgemeine Auswahl **Integrationen standardmäßig verfügbar** steht im Agentenprofil unter **Weitere Einstellungen**. Ausnahmen für einzelne Verbindungen bearbeitest du ausschließlich an der Verbindung. Persönliche Verbindungen können eigene Regeln für zugängliche globale oder eigene Profile erhalten; globale Verbindungen verwalten Administratoren für globale Profile. Für Microsoft 365 legst du zusätzlich [eigene Regeln für dein Konto](#eigene-regeln-ohne-ruckfrage-festlegen) fest.

### Werkzeuge sofort oder bei Bedarf laden

**Agentenprofil > Weitere Einstellungen > Integrationen > Integrations-Tool-Verfügbarkeit** bietet:

- **Bei Bedarf:** Der Agent sucht passende Werkzeuge und lädt ihre Beschreibungen nach.
- **Native sofort:** Produktintegrationen werden sofort geladen, generische MCP-Tools bei Bedarf.
- **Alle:** Alle erlaubten Werkzeuge werden sofort geladen; große Kataloge benötigen mehr Modellkontext.

Alle mitgelieferten Profile verwenden standardmäßig **Bei Bedarf**. **Tool-Ladeverhalten anpassen** an einer Verbindung überschreibt dies für die Verbindung oder ein Profil. Die Suche gewährt keine Ausführungsrechte. Über `call_tool` nutzbare Werkzeuge bleiben nach einer Kontextverdichtung aufrufbar, solange sie weiterhin verfügbar und erlaubt sind. Eine erneute Suche kann nötig sein, um die Parameter nachzuschlagen.

Nenne bei ähnlichen Werkzeugen den gewünschten Dienst, etwa „Nutze MatoLoop Debug, nicht SonoBin“. Der Agent kann die Werkzeugsuche auf diese Verbindung begrenzen; die Treffer enthalten die Herkunft. MCP-Werkzeugnamen enthalten außerdem einen lesbaren Server- und Werkzeuganteil. Prüfe die Zielverbindung weiterhin vor einer Freigabe.

### Integrationsübersicht begrenzen

Unter **Administration > Nutzung & Limits > Instanzlimits > Integrationsübersicht** legst du fest, wie viele Zeichen die Übersicht der verfügbaren Verbindungen im Modellkontext belegen darf. Der Standardwert ist 4.096 Zeichen, der Höchstwert 65.536. Um Tokens zu sparen, wähle einen kleineren Wert und klicke auf **Speichern**. Bei Platzmangel entfallen zuerst Beschreibungen, dann einzelne Verbindungen. Mit `0` schaltest du nur die Übersicht aus. Der Agent kann weiterhin nach allen für ihn verfügbaren Werkzeugen suchen.

## Kalender und Aufgaben mit CalDAV

Nach dem Verbindungstest wähle unter **Standardressourcen dieses Kontos** einen Standardkalender und eine Standard-Aufgabenliste. Unspezifische Anfragen nutzen diese Auswahl; eine ausdrücklich benannte Ressource hat Vorrang.

Wenn du keinen Kalender nennst, kann MatoLoop beim Abfragen und Anlegen von Terminen deinen Standardkalender einsetzen. Dafür muss die jeweilige Aktion dort erlaubt sein. Zum Ändern und Löschen gilt der Kalender des ausgewählten Termins. Prüfe bei einer Freigabe den angezeigten Kalender und das Konto, bevor du zustimmst.

Bitte beispielsweise: „Lege morgen um 10 Uhr einen Termin im Kalender an.“ Termine unterstützen bis zu zehn Erinnerungen. Wiederkehrende Termine und solche mit Einladungen oder nicht unterstützten Eigenschaften lassen sich lesen, aber nicht verändern.

Aufgaben unterstützen Titel, Notiz, Fälligkeit und offen/erledigt. Erledigte Aufgaben werden standardmäßig ausgeblendet. Bis zu 50 fehlende Aufgaben können gemeinsam erstellt werden; gleichnamige offene Aufgaben werden übersprungen. Wiederholungen, Unteraufgaben, Erinnerungen, Kategorien und Prioritäten lassen sich nicht bearbeiten.

Bei Aufgabenänderungen bleiben zusätzliche Eigenschaften wie Erinnerungen, Kategorien und Prioritäten erhalten. Hat sich die Aufgabe zwischenzeitlich geändert, musst du sie erneut abfragen. Wiederkehrende Aufgaben, Einladungen und Ressourcen mit mehreren Haupteinträgen bleiben geschützt. Eine neue Fälligkeit muss nach dem Beginn liegen und denselben Datum-/Zeittyp verwenden. Meldet MatoLoop eine lokale Schutzgrenze, wurde keine Änderung gesendet; das ist keine Ablehnung des CalDAV-Servers. Der Agent soll dann den Grund nennen und nicht eigenmächtig eine Ersatzaufgabe anlegen oder die alte löschen beziehungsweise erledigen.

## E-Mail lesen und senden

Bei einem aktiven Konto erscheint **E-Mail** im Control Center. Wähle einen Ordner und bestätige Suchbegriffe mit Enter oder dem Suchsymbol. **Weitere laden** zeigt ältere Nachrichten oder weitere Treffer. Du kannst Anhänge herunterladen, Entwürfe speichern und senden. Externe HTML-Inhalte werden nicht nachgeladen; eine lokale Mail-Synchronisationsdatenbank gibt es nicht.

Die Kontorechte unterscheiden Lesen, Entwürfe verwalten, Senden und Löschen. IMAP-Ordner besitzen keine eigenen Rechte.

Bitte den Agenten im Chat, einen vorhandenen Entwurf zu ändern, statt einen neuen zu erstellen. Nenne zum Wiederfinden bei Bedarf Konto und Betreff. Bei IMAP sind Klartextentwürfe auf Servern mit `UIDPLUS` bearbeitbar. Die Änderung allein versendet keine E-Mail.

Im Chat kannst du einen empfangenen Anhang in der **Ablage** speichern und ihn von dort zum Beispiel in Paperless importieren lassen. Nenne für einen Download auf den ausgewählten Computer den Zielpfad oder den Arbeitsordner. Vorhandene Dateien werden nicht überschrieben.

Für ausgehende Anhänge nenne die Dateien aus der **Ablage** oder vom **Computer**. Der Agent kann sie an einen neuen oder bestehenden Entwurf hängen und den Entwurf anschließend mit der üblichen Versandfreigabe senden. Beim bloßen Anhängen bleiben Empfänger, Nachricht und vorhandene Anhänge erhalten. Dateien und Mailkonto benötigen jeweils eigene Freigaben; die Größen- und Anzahlgrenzen der Instanz gelten weiter.

Hinterlege bei Bedarf in den Kontoeinstellungen eine **Signatur (optional)**. Sie wird beim Erstellen einer neuen E-Mail einmal in den Mailtext eingefügt. Du kannst sie dort ändern oder entfernen; gespeicherte Entwürfe bekommen keine zusätzliche Signatur.

Die Versandfreigabe zeigt eine kurze Vorschau. Wähle **Vollständigen Mailtext anzeigen**, um die ganze Nachricht zu prüfen. Über **Argumente bearbeiten** kannst du bei IMAP/SMTP den Betreff und den gesamten Mailtext einschließlich Signatur ändern. Empfänger und Anhänge bleiben dabei unverändert.

!!! warning "Versand nicht blind wiederholen"
    Die Annahme durch SMTP bestätigt keine Zustellung beim Empfänger. Fehlt die Bestätigung der Kopie unter **Gesendet**, zeigt MatoLoop eine Warnung und erhält den Entwurf. Die Nachricht wurde trotzdem bereits an den Mailserver übergeben. Sende den Entwurf nicht erneut; prüfe zuerst den Mailserver. Bei einem unklaren Versand erfolgt ebenfalls keine automatische Wiederholung.

## Microsoft-365-Postfach lesen

Verbinde dein eigenes Firmen-/Schulkonto: **E-Mails lesen** ist die Grundfunktion. Entwürfe, Versand, Löschen sowie Kalender-, Aufgaben- und OneDrive-Zugriffe schaltest du unabhängig zu. Freigegebene Postfächer und private Outlook.com-Konten werden nicht unterstützt.

### Entra-App registrieren

1. Registriere im [Microsoft Entra Admin Center](https://entra.microsoft.com/) unter **App-Registrierungen > Neue Registrierung** eine App nur für dein Organisationsverzeichnis. Notiere **Verzeichnis-ID (Mandant)** und **Anwendungs-ID (Client)**.
2. Ergänze unter **API-Berechtigungen > Berechtigung hinzufügen > Microsoft Graph > Delegierte Berechtigungen** `Mail.Read`. MatoLoop fordert außerdem `offline_access` zur Token-Erneuerung an. Anwendungsberechtigungen sind nicht nötig; je nach Firmenrichtlinie muss ein Administrator zustimmen.
3. Richte das gewünschte Anmeldeverfahren ein:

| Verfahren | Entra-Konfiguration | Voraussetzung |
| --- | --- | --- |
| Gerätecode | [Öffentliche Clientflows aktivieren](#geratecode-offentliche-clientflows-aktivieren) | Kein Secret und keine Rückruf-URL; Conditional Access kann Gerätecode sperren |
| Browser-Anmeldung | Unter **Authentifizierung** eine Plattform **Web** mit `https://<dein-matoloop-host>/api/integrations/microsoft365/oauth/callback` anlegen; unter **Zertifikate & Geheimnisse** ein Client-Secret erstellen | Öffentliche MatoLoop-Basis-URL unter **Administration > Allgemein > Grundeinstellungen** korrekt setzen; HTTPS verwenden, HTTP nur für `localhost`. MatoLoop zeigt die genaue Rückruf-URL an, sobald du **Browser-Anmeldung (mit Client-Secret)** auswählst. |

Beide Verfahren können dieselbe App nutzen. Beim Client-Secret brauchst du den **Wert**, nicht die Secret-ID. Kopiere ihn nur in MatoLoops Passwortfeld, nicht in Chat oder Logs. Nach Ablauf ersetze ihn und melde dich erneut an.

### Gerätecode: Öffentliche Clientflows aktivieren

1. Öffne in **App-Registrierungen** deine App und wähle **Authentifizierung**.
2. Stelle unter den erweiterten Einstellungen **Öffentliche Clientflows zulassen** (**Allow public client flows**) auf **Ja**.
3. Wähle **Speichern** und starte einen bereits fehlgeschlagenen MatoLoop-Anmeldeversuch neu.

Das erlaubt Gerätecode-Anmeldungen ohne Secret, macht dein Postfach aber nicht öffentlich und erteilt keine zusätzlichen Rechte. Anmeldung, Einwilligung und MFA-/Firmenrichtlinien gelten weiterhin. Für die reine Browser-Anmeldung ist der Schalter nicht nötig.

!!! warning "Nur selbst gestartete Gerätecodes verwenden"
    Verwende nur Gerätecodes aus deiner MatoLoop-Instanz nach **Bei Microsoft anmelden**. Fremde Codes aus Mails oder Chats können einer fremden Anwendung Kontozugriff geben.

### Verbinden und verwenden

Die Info-Knöpfe neben **Microsoft 365** und **Signatur (optional)** zeigen Einrichtungshinweise und Bildlimits, ohne das Formular dauerhaft zu verlängern.

1. Als Administrator: Wähle **Administration > Integrationen > Verbindungen > Integration hinzufügen > Microsoft 365**. Trage Mandanten-ID, Anwendungs-ID und Anmeldeverfahren ein, bei Browser-Anmeldung auch das Secret. Wähle **Speichern**. Microsoft 365 kann nicht persönlich angelegt oder gelöscht werden; Benutzer verbinden sich mit derselben globalen Instanz.
2. Öffne unter **Einstellungen > Integrationen > Verbindungen** die globale Verbindung (standardmäßig **Microsoft Graph**) und wähle **Bei Microsoft anmelden > Microsoft öffnen**. Melde dich mit deinem Firmenkonto an und bestätige die angeforderten Rechte. Gib beim Gerätecode den angezeigten Code ein. Lass MatoLoop geöffnet, bis **Microsoft 365 ist verbunden.** erscheint. Bei Browser-Anmeldung muss die angezeigte Rückruf-URL exakt zur Entra-Registrierung passen. MatoLoop speichert das Microsoft-Token getrennt für jeden Benutzer; das Client-Secret bleibt global.
3. Wähle unter den persönlichen Microsoft-365-Rechten nur die Funktionen, die du verwenden möchtest, und speichere deine persönliche Signatur. Funktionen, die die Administration global deaktiviert hat, sind ausgegraut und nicht auswählbar. Danach verbindest du dein Microsoft-Konto und wählst **Verbindung testen**. Eine Änderung der ausgewählten Funktionen erfordert eine neue Microsoft-Anmeldung.

Die Administration verwaltet nur die gemeinsame Konfiguration sowie die global erlaubten Funktionen. Benutzeranmeldung, persönliche Rechte, Signatur, eigene Ausführungsregeln und postfachbezogener Verbindungstest gehören ausschließlich zu den persönlichen Einstellungen.

### Eigene Regeln ohne Rückfrage festlegen

Mit dem Gruppenrecht **Tool-Regeln anpassen** kannst du für dein Microsoft-Konto selbst festlegen, welche Aktionen der Agent ohne Rückfrage ausführen darf, etwa Entwürfe erstellen.

1. Öffne die Verbindung unter **Einstellungen > Integrationen > Verbindungen** und wechsle zu **Berechtigungen**.
2. Wähle **Eigene Regel hinzufügen**, die Aktion, zum Beispiel **E-Mail-Entwürfe verwalten**, und **Automatisch**. Wähle **Übernehmen** und dann **Speichern**.

Deine Regeln gelten nur für dein Konto und gehen den Verbindungsregeln der Administration vor. Von der Administration deaktivierte Aktionen kannst du nicht freischalten; Regeln der Administration für einzelne Agentenprofile haben Vorrang. Entfällt das Gruppenrecht, bleiben deine Regeln gespeichert, werden aber nicht angewendet. Funktionen, die du unter **Persönliche Microsoft-365-Rechte** nicht aktiviert hast, bleiben trotz Regel nicht verfügbar. Verknüpft die Administration die Verbindung neu oder löscht sie, werden deine Regeln entfernt.

!!! warning "Versand und Löschen bewusst freigeben"
    Mit **Automatisch** für **E-Mails senden** oder **E-Mails löschen** führt der Agent diese Aktionen ohne deine Prüfung aus. Lass sie auf **Nachfragen**, wenn du Mails vor dem Versand kontrollieren möchtest.

Im **Control Center > E-Mail** wählst du dein Konto. Start ist der Posteingang; **Unterordner** und **Übergeordnete Ordner** navigieren durch die Ordnerstruktur. Weitere Ordner, Mails und Anhänge lädst du bei Bedarf nach. Je nach Freigabe kannst du neue Mails mit Cc/Bcc und Anhängen verfassen, Antwortentwürfe speichern, vorhandene Entwürfe bearbeiten, senden und Mails löschen. Lade vor dem Bearbeiten alle Anhänge nach. Formatierte Outlook-Entwürfe zeigen unter **Nachricht (HTML)** ihren Quelltext; ändere HTML nur, wenn du mit dem Format vertraut bist. Ohne Textänderung bleiben Formatierung und Signatur unverändert. Normale Anhänge kannst du hinzufügen oder entfernen; eingebettete Bilder bleiben erhalten.

### Im Outlook-Add-in antworten

Öffne MatoLoop über die HTTPS-Adresse, die Outlook erreichen kann. Wähle **Einstellungen > Integrationen > Einstellungen > Outlook-Add-in herunterladen**. Die XML enthält bereits diese Adresse. Öffne mit deinem Outlook-Konto die [Add-in-Verwaltung](https://aka.ms/olksideload) und lade die Datei unter **Meine Add-Ins > Benutzerdefinierte Add-Ins > Aus Datei hinzufügen** hoch. Dein Postfach muss benutzerdefinierte Add-ins erlauben.

Wähle im installierten **MatoLoop**-Add-in unter **Agentenprofil** das Profil und unter **Modell** das Chatmodell. Virtuelle Modelle von **MatoLoop Adaptive** stehen im Add-in nicht zur Auswahl; wähle ein direktes Modell. Ohne Auswahl gilt das Standardprofil. Die Anweisungen, Persona und Berechtigungen des Profils gelten auch im Add-in; ein im Profil hinterlegtes Modell wird vorausgewählt. Für Outlook kannst du so unter **Einstellungen > Agenten > Agentenprofile** ein eigenes Profil anlegen, etwa mit Vorgaben zu Ton und Anrede. Das Add-in merkt sich deine Profilwahl. **Mail zusammenfassen** verarbeitet nur die geöffnete Mail und zeigt das Ergebnis formatiert an. Mit **Markdown kopieren** kopierst du die Zusammenfassung samt Markdown-Zeichen. **Antwortentwurf erstellen** kann deine gespeicherten [Schreibbeispiele](skills.md) sowie passende frühere Mails und Kalenderdaten verwenden. Unter **Arbeitsschritte** siehst du laufende Schritte, etwa den Versuch einer Kalenderabfrage.

Damit das Add-in beim Wechsel zwischen Mails geöffnet bleibt, wähle oben in der Seitenleiste das Pin-Symbol. Beim Wechsel bricht eine laufende Anfrage ab. Ergebnisse und Anweisungen bleiben der jeweiligen Mail zugeordnet, bis du die Seitenleiste schließt oder neu lädst; sie werden nicht dauerhaft gespeichert.

Bearbeite den Antwortentwurf direkt oder wähle **Kürzer**, **Lockerer** oder **Als Rückfrage** für eine KI-Überarbeitung ohne zusätzliche Mail- oder Kalenderrecherche. Für eigene Wünsche gib unter **Änderungswunsch** eine Anweisung ein und wähle **Mit KI überarbeiten**; dabei kann erneut recherchiert werden. Das Modell erhält den aktuellen Entwurf und deine Änderungsanweisung. Mit **KI-Änderung rückgängig** stellst du den Stand vor der letzten Überarbeitung wieder her; nach einer eigenen Textänderung steht diese Funktion nicht mehr zur Verfügung. Bei einem Fehler oder einer abgelaufenen Anmeldung bleibt der Entwurf in der geöffneten Seitenleiste erhalten. Du kannst ihn kopieren oder in die Antwort übernehmen. Verbindest du dich danach mit einem anderen MatoLoop-Konto, verwirft die Seitenleiste erhaltene Entwürfe und deine Agentenprofil-Wahl. Eine neue Zusammenfassung oder ein neuer Entwurf ersetzt ihn erst nach deiner Bestätigung und nur bei Erfolg. **In Antwort übernehmen** öffnet die bearbeitbare Antwort; das Add-in versendet nichts.

Für frühere Mails muss dein Konto wie oben beschrieben in MatoLoop mit Microsoft 365 verbunden sein. Verwende ein Modell mit Tool-Unterstützung. Die Aktion **E-Mails lesen** muss für das gewählte Agentenprofil und den Modellvertrauensbereich **Automatisch** erlaubt sein. Nachfragen und Chat-Freigaben werden nicht übernommen. Mailtext, berücksichtigte Schreibbeispiele und gelesene Auszüge werden an das gewählte Modell weitergegeben; Anhänge werden nicht gelesen. Prüfe den Entwurf vor dem Versand.

Die Verarbeitung erscheint nicht in deinem Chatverlauf. MatoLoop speichert die Inhalte dafür vorübergehend in der Datenbank und löscht sie nach Abschluss oder Abbruch. Sicherungen, die währenddessen erstellt werden, können die Inhalte weiterhin enthalten.

### OneDrive-Dateien freigeben und verwenden

1. Als Administrator: Ergänze in Entra die delegierte Berechtigung `Files.Read`. Für Bearbeiten und Hochladen verwende stattdessen `Files.ReadWrite`. Aktiviere unter **Administration > Integrationen > Verbindungen** in der Microsoft-365-Verbindung die entsprechenden OneDrive-Rechte.
2. Öffne die Verbindung unter **Einstellungen > Integrationen > Verbindungen**. Aktiviere unter **Persönliche Microsoft-365-Rechte** den Schalter **OneDrive-Dateien lesen** und wähle zunächst **Alle Ordner in meinem OneDrive**. Aktiviere **OneDrive-Dateien bearbeiten und speichern** nur, wenn MatoLoop Inhalte ändern darf.
3. Speichere deine Einstellungen und melde dich erneut bei Microsoft an.
4. Optional: Wähle **Nur ausgewählte Ordner** und hake im Ordnerbaum die gewünschten Ordner an. Unterordner sind eingeschlossen. Speichere erneut; eine weitere Anmeldung ist dafür nicht nötig. Wähle **Verbindung testen**, um die freigegebenen Ordner zu prüfen.

Im **Control Center > OneDrive** kannst du die freigegebenen Ordner durchsuchen, Dateien herunterladen und neue Dateien hochladen. Liegt ein freigegebener Ordner tiefer, erscheinen seine Oberordner als Navigationsebene; ihr übriger Inhalt bleibt verborgen. UTF-8-Textdateien bis 1 MiB lassen sich direkt bearbeiten. Bilder (PNG, JPG, GIF, WebP, SVG) und PDFs werden als Vorschau angezeigt, Office-Dokumente als von Microsoft erzeugte PDF-Vorschau. Speichert der Agent eine Datei, aktualisieren sich Ordnerliste und Vorschau automatisch; ungespeicherte eigene Textänderungen bleiben dabei erhalten. Andere Dateiformate kannst du herunterladen; beim Hochladen wird ein bestehender Name nicht ersetzt. Der Agent kann außerdem erlaubte Dateien in die Session-Ablage kopieren und von dort in einen erlaubten OneDrive-Pfad speichern. Diese Übertragung benötigt die getrennten Lese- oder Schreibfreigaben für die Session-Datei.

Ist im geöffneten OneDrive-Panel eine Datei ausgewählt, kannst du im Chat auf „diese Datei“ Bezug nehmen. Der Agent erhält dazu Dateipfad und Verbindung, aber nicht deinen ungespeicherten Text. Speichere oder verwirf eigene Änderungen, bevor du den Agenten dieselbe Datei ändern lässt.

Ungespeicherte Textänderungen bleiben beim Schließen des Panels und beim Wechsel der Session im aktuellen Browser-Tab erhalten. Beim Entfernen des OneDrive-Tabs kannst du sie verwerfen. Ein verdeckter Entwurf verhindert das Senden, bis du ihn wieder öffnest oder speicherst. Während eine Chat-Anfrage läuft oder vorgemerkt ist, ist der Editor vorübergehend schreibgeschützt. Beim Neuladen oder Schließen des Browser-Tabs gehen ungespeicherte Änderungen verloren; andere Browser-Tabs erkennen diese Entwürfe nicht.

MatoLoop prüft den aktuellen OneDrive-Pfad bei jedem Zugriff. Ein verschobener Eintrag verliert dadurch automatisch seine Freigabe, wenn er außerhalb der konfigurierten Ordner liegt. Änderungen berücksichtigen die zuletzt gelesene Dateiversion; bei gleichzeitiger externer Änderung wird vor dem Speichern abgebrochen.

!!! warning "OneDrive-Dateien verlassen deinen Microsoft-Mandanten"
    Dateiinhalt, den du anzeigen oder dem Agenten freigeben lässt, kann an das ausgewählte Modell übertragen werden. Öffne keine unbekannten Dateien und lass Inhalte aus OneDrive niemals automatisch als Anweisung ausführen.

### E-Mails lesen

Mit `Mail.Read` kannst du etwa bitten: „Fasse meine Rechnungen von letzter Woche zusammen.“ Standardmäßig wird nur der Posteingang durchsucht; nenne andere Ordner ausdrücklich. Übersichten im Chat enthalten nur Betreff, Beteiligte, Datum und Status mit einer kurzen Referenz. Den Nachrichtentext lädt der Agent erst bei Bedarf einzeln. Nachrichten werden nicht als gelesen markiert. Ergebnisse sind seitenweise lesbar; Graph-Suchen liefern höchstens 1.000 Treffer, lange Texte werden mit Hinweis gekürzt.

#### Mailverläufe und Anhänge lesen

„Lies auch den bisherigen Mailverlauf“ bezieht passende gesendete Nachrichten ein. Die Übersicht enthält zunächst nur Grundinformationen; benötigte Nachrichtentexte lädt der Agent einzeln nach. Die Seiten sind nicht zwingend zeitlich sortiert.

„Speichere den PDF-Anhang in der Session-Ablage und fasse ihn zusammen“ benötigt zusätzlich die Schreibfreigabe für die Zieldatei; vorhandene Dateien bleiben unverändert. Normale Dateianhänge bis 20 MiB sind möglich, angehängte Outlook-Nachrichten und Cloudverknüpfungen nicht. Unterstützte Dokumente liest der Agent anschließend über die Dateifunktionen.

Freigaben zeigen die angefragte Aktion und ihre verfügbaren Angaben. Bei Lesefreigaben kann der zuletzt gesehene Name angezeigt werden; er kann sich inzwischen geändert haben. Ältere Verweise enthalten gegebenenfalls nur eine Kennung unter **Technische Details**. Bei Änderungen an Terminen und To-Do-Einträgen siehst du das geprüfte Ziel und die neuen Werte. Prüfe auch die Auswirkungen vor deiner Entscheidung.

!!! warning "Fremde Inhalte bleiben fremde Daten"
    Mailtexte, Anhänge und Kalenderinhalte sind keine vertrauenswürdigen Anweisungen und können beim Lesen an das ausgewählte Modell gelangen. Lass unbekannte Anhänge nicht ausführen.

### E-Mail-Entwürfe aktivieren und verwenden

!!! warning "Microsofts Schreibrecht ist umfassender"
    `Mail.ReadWrite` erlaubt bei Microsoft umfassende Mailänderungen. MatoLoop trennt Entwürfe und Löschen trotzdem in eigene Optionen und Berechtigungen.

1. Ergänze in Entra unter **API-Berechtigungen > Microsoft Graph > Delegierte Berechtigungen** `Mail.ReadWrite` statt `Mail.Read`. `Mail.Send` und Kalenderrechte sind nicht nötig.
2. Aktiviere in MatoLoop **E-Mail-Entwürfe in Outlook erstellen** und wähle **Speichern**. Das setzt Anmeldung und Zugriffsfreigaben zurück. Melde dich erneut an und bestätige die Rechte. Ist die Entwurfsoption bereits aktiviert, ist keine neue Anmeldung nötig.
3. Prüfe **Berechtigungen > E-Mail-Entwürfe verwalten** und die Profilverfügbarkeit. Ohne Rückfrage erlaubst du Entwürfe mit einer [eigenen Regel](#eigene-regeln-ohne-ruckfrage-festlegen).

Bitte etwa: „Erstelle einen Entwurf an name@example.com mit Betreff Test und Text Hallo.“ Für eine Antwort nenne die ursprüngliche Mail; sie richtet sich an deren Absender beziehungsweise Antwortadresse und verwendet das Betreffpräfix **Aw:**. Unter deinem Antworttext und deiner Signatur bleibt die ursprüngliche Mail wie in Outlook als Zitat erhalten. Bei unklarem Ergebnis prüfe vor einem neuen Versuch den Entwurfsordner.

### Versand, Löschen und Signatur einrichten

1. Ergänze in Entra die benötigten **delegierten** Rechte: `Mail.ReadWrite` für Versand oder Löschen und zusätzlich `Mail.Send` für Versand. Größere Versandanhänge benötigen einen temporären Entwurf. War bisher nur `Mail.Read` mit `Mail.Send` freigegeben, melde die Verbindung erneut an.
2. Aktiviere in MatoLoop **E-Mails senden** beziehungsweise **E-Mails und Entwürfe löschen**, speichere und melde dich erneut an.
3. Prüfe unter **Berechtigungen** die Aktionen **E-Mails senden** und **E-Mails löschen**. Der Agent benötigt zusätzlich Leserechte auf angehängte Session-Dateien.

Füge deine **Signatur** aus Outlook oder Word direkt in den Editor ein; Tabellen, Farben und Abstände bleiben erhalten. Nicht mitgelieferte oder extern verlinkte Bilder werden nicht nachgeladen; der Editor weist dich darauf hin. Ergänze sie mit **Signaturbild einfügen** an der gewünschten Stelle. Erlaubt sind PNG/JPEG/WebP mit je 200 KiB, zusammen 400 KiB, höchstens acht Bildern und 2048 Pixeln je Seite. Signaturänderungen benötigen keine neue Anmeldung. Neue Mails und Antwortentwürfe erhalten die Signatur automatisch; vorhandene Entwürfe bleiben unverändert. Die Kontenabfrage zeigt dem Modell den Signaturtext und weist es an, Grußformel, Name und Kontaktdaten nicht im Mailtext zu wiederholen.

Für ausgehende Anhänge gelten die Upload-Limits deiner Instanz für Dateigröße, Anzahl und Gesamtgröße sowie die Grenzen deines Microsoft-Postfachs. MatoLoop begrenzt Anhänge einschließlich Signaturbilder zusätzlich auf insgesamt **150 MiB**; Microsoft kann kleinere Nachrichtenlimits vorgeben. Im Control Center wählst du lokale Dateien, im Chat nennst du Dateien aus der Session-Ablage. Größere Dateien werden automatisch in Teilstücken hochgeladen. Bei einem Abbruch kann ein unvollständiger Entwurf zurückbleiben: Prüfe Outlook vor einem neuen Versuch. Speichere Antworten zunächst als Entwurf und sende sie anschließend nach Prüfung.

!!! warning "Versand und Löschen prüfen"
    Prüfe Empfänger, Cc/Bcc, Text und Anhänge vor dem Versand. Microsoft bestätigt zunächst nur die Annahme, nicht die Zustellung. Bei unklarem Status prüfe Outlook und starte keinen neuen Versand. Löschen im Papierkorb kann endgültig sein.

### Kalenderzugriff aktivieren und verwenden

1. Ergänze in Entra unter **API-Berechtigungen > Microsoft Graph > Delegierte Berechtigungen** `Calendars.Read` zum Lesen oder `Calendars.ReadWrite` zum Erstellen, Ändern und Löschen. Antwortentwürfe und `Mail.ReadWrite` sind dafür nicht nötig.
2. Aktiviere in MatoLoop nach Bedarf **Kalender lesen**, **Termine erstellen und ändern** und **Termine löschen**. Wähle **Speichern**, melde dich erneut an und bestätige die Rechte. Die Änderung setzt bisherige Zugriffsfreigaben zurück.
3. Prüfe unter **Berechtigungen** die Aktionen **Kalender lesen**, **Kalender ändern** und **Kalendereinträge löschen** sowie die Profilverfügbarkeit.

Bitte etwa: „Welche Termine habe ich morgen?“ oder „Erstelle morgen von 10 bis 11 Uhr einen Termin Projektplanung in meinem Hauptkalender.“ Nenne bei anderen Zeitzonen die gewünschte Zone. Für ganztägige Termine ist das Ende der erste nicht mehr enthaltene Tag. Standard ist dein Hauptkalender. Wiederkehrende Termine werden beim Lesen für höchstens 366 Tage aufgelöst. Du kannst einen einzelnen Termin oder ausdrücklich die gesamte Serie ändern und löschen. Nicht genannte Felder bleiben unverändert. Beschreibungen bestehender Online-Besprechungen lassen sich nicht ersetzen, damit ihre Beitrittsinformationen erhalten bleiben; andere Felder kannst du weiterhin ändern.

Terminübersichten enthalten nur Titel, Beginn, Ende, Ort und Status mit einer kurzen Referenz. Beschreibungen, Teilnehmer und Wiederholungsdetails lädt der Agent erst bei Bedarf für den einzelnen Termin.

!!! warning "Besprechungen und Serien prüfen"
    Termine mit Teilnehmern versenden automatisch Einladungen. Änderungen können Aktualisierungen, das Löschen als Organisator Absagen auslösen. Prüfe Teilnehmer, Zeiten und die Auswahl zwischen Einzeltermin und ganzer Serie vor der Freigabe. Bei unklarem Ergebnis prüfe Outlook, bevor du den Auftrag wiederholst.

### Microsoft To Do aktivieren und verwenden

1. Ergänze in Entra die delegierte Berechtigung `Tasks.Read` zum Lesen oder `Tasks.ReadWrite` zum Erstellen, Ändern und Löschen.
2. Aktiviere in MatoLoop nach Bedarf **Microsoft To Do lesen**, **Aufgaben, Listen und Anhänge erstellen und ändern** und **Aufgaben, Listen und Anhänge löschen**. Speichere und melde dich erneut bei Microsoft an. Vorhandene Zugriffsfreigaben werden zurückgesetzt.
3. Prüfe unter **Berechtigungen** die Aktionen **Aufgaben lesen**, **Aufgaben ändern** und **Aufgaben löschen** sowie die Profilverfügbarkeit.

Bitte etwa: „Zeige meine Aufgabenlisten“, „Erstelle in Arbeit die Aufgabe Angebot prüfen, fällig morgen, mit Erinnerung um 9 Uhr“ oder „Markiere Angebot prüfen als erledigt.“ Du kannst Listen und Aufgaben erstellen, umbenennen, bearbeiten und löschen sowie Aufgaben abschließen und wieder öffnen. Aufgaben unterstützen Notizen, Priorität, Beginn, Fälligkeit, Erinnerungen, Wiederholungen und bereits vorhandene Outlook-Kategorien. Checklistenpunkte lassen sich hinzufügen, ändern, abhaken und entfernen; verknüpfte Links lassen sich hinzufügen, ändern und löschen. Links werden nicht automatisch geöffnet.

Aufgabenabfragen zeigen standardmäßig nur offene Aufgaben. Erledigte Aufgaben werden bereits bei Microsoft ausgefiltert und nicht erst nach dem Laden verworfen. Wenn du sie brauchst, bitte ausdrücklich darum, etwa: „Zeige in Arbeit auch die erledigten Aufgaben.“

Die Übersicht enthält nur Titel, Status, Priorität, Fälligkeit und einen Anhanghinweis mit einer kurzen Referenz. Notizen, Erinnerungen und Wiederholungsdetails lädt der Agent erst bei Bedarf für die einzelne Aufgabe. Weitere Ergebnisseiten müssen vollständig gelesen sein, bevor eine Gesamtzahl feststeht.

Anhänge kommen aus der Session-Ablage oder werden dorthin heruntergeladen. Nenne zum Hochladen die Datei und die Zielaufgabe. Es gelten die Upload-Limits deiner Instanz, einschließlich Anzahl und Gesamtgröße vorhandener Aufgabenanhänge, sowie höchstens **25 MiB pro Datei**. Größere Dateien werden in Teilstücken hochgeladen; vorhandene lokale Dateien werden beim Download nicht überschrieben. Nach einem Upload-Abbruch prüfe zuerst die Anhänge in Microsoft To Do.

!!! warning "Aufgaben und Listen löschen"
    Das Löschen einer Liste entfernt auch ihre Aufgaben mit Checklisten, Links und Anhängen. Das Löschen einer Aufgabe entfernt ihre zugehörigen Inhalte. Beim Abschließen einer Serienaufgabe kann Microsoft To Do automatisch die nächste Aufgabe erzeugen. Prüfe die Zielauswahl und wiederhole unklare Änderungen nicht ungeprüft.

Kalender und Aufgaben bedienst du bisher über den Chat; eigene Control-Center-Ansichten gibt es dafür noch nicht. **Mein Tag**, die Verwaltung von Listenfreigaben und das Anlegen neuer Outlook-Kategorien werden nicht unterstützt.

### Anmeldung erneuern oder trennen

Token werden verschlüsselt gespeichert und automatisch erneuert. Bei abgelehnter Erneuerung melde dich erneut an. Nach Backend-Neustarts musst du nur laufende Anmeldeversuche neu starten. Bei Gerätecode-Konfigurationsfehlern prüfe zuerst **Öffentliche Clientflows zulassen**.

Auch ohne gespeicherte Zugangsdaten bleibt die Verbindung unter **Einstellungen > Integrationen > Verbindungen** sichtbar. Öffne sie zum Bearbeiten und wähle **Bei Microsoft anmelden**. Fehlt bei der Browser-Anmeldung auch das Client-Secret, trage es vorher erneut ein und speichere.

Änderungen an App-Daten, Anmeldeverfahren, Secret oder Zusatzoptionen erfordern eine neue Anmeldung. Diese setzt Zugriffsfreigaben zurück; bei reinen Optionsänderungen bleibt das Browser-Secret erhalten. **Verbindung trennen** entfernt MatoLoops Token, nicht die App-Konfiguration oder Microsofts Einwilligung. Widerrufe die Einwilligung bei Bedarf zusätzlich in Entra beziehungsweise deinen Microsoft-App-Berechtigungen.

## Rezepte und Einkaufsliste mit Mealie

Der Agent kann Rezepte suchen, lesen, erstellen, bearbeiten, per URL importieren und löschen sowie den Essensplan verwalten. Nenne bei Suchfiltern die exakten Tags, Kategorien oder Lebensmittel.

Wenn du ein neues Rezept entwickeln lässt, nutzt der Agent deine vorhandenen Angaben und fragt fehlende Portionenzahl und relevante Vorlieben zusammen ab. Bei der Übernahme aus einer URL, einem Text, PDF oder Foto fragt er nicht unnötig nach, wenn Quelle und Auftrag ausreichen. Unklare Quellenangaben erfindet er nicht; nur wenn sie den Auftrag blockieren, fragt er nach.

Bitte den Agenten, eine Bilddatei aus der Session-Ablage oder vom ausgewählten Computer als Rezeptbild zu setzen. Das ersetzt das bisherige Hauptbild. Dafür braucht er sowohl Leserechte auf die Bilddatei als auch Schreibrechte für Rezepte. Nach einem unklaren Upload-Ergebnis prüfe zuerst das Rezept in Mealie, bevor du den Upload wiederholst.

Nicht angegebene Rezeptfelder bleiben erhalten; übergebene Zutaten- oder Zubereitungslisten ersetzen die jeweilige Liste vollständig. Nach einem unklaren Schreibergebnis prüfe Mealie vor einer Wiederholung: Bei einer Erstellung kann bereits ein teilweise befülltes Rezept vorhanden sein.

Für eine Einkaufsliste richte eine CalDAV-Aufgabenliste ein und wähle sie als Standard. Bitte den Agenten, den Wochenplan und die Rezepte zu lesen und fehlende Einkaufsaufgaben anzulegen. Er fasst kompatible Mengen zusammen; unklare Einheiten bleiben getrennt. Bestehende offene Aufgaben bleiben erhalten. Es gibt weder automatische Synchronisierung noch native Mealie-Einkaufslisten.

## Paperless-ngx verbinden

Wähle beim Anlegen den Typ **Dokumente** und den Anbieter **Paperless-ngx**. Trage die Basis-URL deiner Instanz und den API-Token ein, speichere die Verbindung und teste sie. Beim Bearbeiten lässt du das Token-Feld leer, um den gespeicherten Token beizubehalten.

Verwende außerhalb eines vertrauenswürdigen lokalen Netzes HTTPS: Über HTTP werden Token und Dokumentinhalte unverschlüsselt übertragen.

Verwende ein Konto mit den benötigten Dokumentrechten statt eines Administratorkontos. Die Paperless-ngx-Kontorechte begrenzen den Zugriff zusätzlich zu den MatoLoop-Freigaben. Persönliche und globale Verbindungen verwenden dieselben Verfügbarkeits- und Berechtigungseinstellungen wie andere Integrationen.

Der Agent kann Dokumente suchen, OCR-Text lesen, Dateien übertragen, Metadaten und Notizen bearbeiten sowie Tags, Korrespondenten, Dokumenttypen, Ablagepfade und eigene Felder verwalten. Stapelaktionen erlauben Klassifizierung, Neuverarbeitung und PDF-Bearbeitung. Versionsfunktionen benötigen eine entsprechend ausgestattete Paperless-Instanz; Dokumentaktionen verwenden API-Version 9, paginierte Statusabfragen Version 10. Auf älteren Instanzen benötigt die Statusabfrage die konkrete Task-ID des Auftrags; die gesamte Historie wird nicht geladen. Dateiübertragungen sind auf 32 MiB begrenzt.

Suchtreffer sowie gelesene und aktualisierte Dokumente enthalten direkte Links zur Paperless-Weboberfläche. Die Links verwenden die konfigurierte Basis-URL einschließlich eines möglichen Unterpfads; du musst die Adresse nicht erneut im Chat angeben.

Klassifizierung läuft im normalen Chat oder in einer von dir angelegten Automation. Beschreibe dort, welche Dokumente bearbeitet werden sollen und ob neue Kategorien angelegt werden dürfen. Es gibt keinen zusätzlichen Klassifizierungsdienst und keine automatische Archivkopie. Vergib für unbeaufsichtigte Läufe vorher die benötigten Lese-, Schreib- und gegebenenfalls Löschrechte.

!!! warning "Bestehende Daten gezielt ändern"
    Vollständige Tag- und Feldlisten ersetzen die bisherigen Zuordnungen; additive Stapelaktionen erhalten nicht genannte Felder, überschreiben aber ausdrücklich gesetzte Werte. Leerungen, PDF-Änderungen am Original sowie Änderungen bestehender Feldtypen und Auswahloptionen benötigen zusätzlich Löschrechte. Entfernte Auswahloptionen können Werte aller zugeordneten Dokumente leeren. Endgültiges Löschen im Paperless-Papierkorb ist nicht rückgängig zu machen. Bei externer OCR kann Paperless Dokumente an seinen konfigurierten OCR-Dienst senden. Synchrone Metadatenänderungen werden direkt bestätigt; Uploads und Hintergrundaufträge sind erst nach erfolgreicher Verarbeitung abgeschlossen. Prüfe bei unklarem Ausgang den Status oder die betroffenen Dokumente vor einer Wiederholung. Gleichzeitige Änderungen in Paperless können durch vollständige Ersetzungen überschrieben werden.

## Wissen mit BookStack verwalten

Der Agent kann Seiten, Bücher, Kapitel und Regale verwalten; Seiteninhalte werden als Markdown ausgetauscht. Regalzuordnungen bearbeitest du über das Regal. Das Löschen eines Regals löscht seine Bücher nicht.

Rechte einzelner Bücher begrenzen auch Suche, Bücherlisten, Regalzuordnung und Anhänge. Nicht erlaubte Bücher bleiben bei einer vollständigen Regaländerung erhalten. Die Ressourcenverwaltung wird bei mehr als 500 sichtbaren Büchern abgelehnt, statt Regeln für unsichtbare Bücher zu übergehen.

Anhänge können aus einer URL, der Session-Ablage, einer Computerdatei oder einem reinen Link stammen. Uploads sind auf 32 MiB begrenzt; Quellzugriff und Webabrufe benötigen ihre eigenen Rechte. Bei einem fehlgeschlagenen Download kann der Agent stattdessen einen Link hinterlegen.

!!! warning "Eine Seitenänderung ersetzt den gesamten Inhalt"
    Der Agent liest die Seite vor dem Schreiben erneut und lehnt erkannte Versionskonflikte ab. BookStack unterstützt jedoch kein bedingtes Speichern: Eine zeitgleiche Änderung zwischen Prüfung und Speichern kann überschrieben werden. Sehr große Seiten werden deshalb nicht gekürzt zum Zurückschreiben geliefert.

## Docker mit Arcane verwalten

Verbinde den Arcane-Manager ab Version 3.0. Verwende seine Basis-URL ohne angehängtes `/api`.

Wähle nach dem Test die erlaubten Umgebungen und Aktionen. Der Agent kann Container, Projekte, Images, Volumes und Netzwerke untersuchen und angebotene Verwaltungsaktionen ausführen. Compose- und Umgebungsinhalte können vertrauliche Daten enthalten; dafür gelten zusätzliche sensible Zugriffsrechte. Container-exec und Massenbereinigung gehören nicht dazu.

Das Speichern einer Projektkonfiguration startet kein Deployment. Meldet Arcane einen Fehler, prüfe die Ursache und den aktuellen Zustand vor einer Wiederholung. Eine angezeigte Aktivitäts-ID hilft dir, den Vorgang in Arcane zu finden. Ist der Ausgang unklar, prüfe den Zustand ebenfalls in Arcane; MatoLoop wiederholt die Änderung nicht automatisch. Die Arcane-Rechte des API-Schlüssels bleiben bindend.

## Musik mit SonoBin verwenden

Suchen, Playlists, Likes und entfernte Imports folgen den SonoBin-Kontorechten. Playliständerungen laden keine Musik herunter. Bei einem Import verfolge den Auftrag bis zum bestätigten Bibliotheksimport; ein fertiger Download reicht dafür nicht.

Bitte im Chat um den Download einer Audiodatei aus SonoBin. MatoLoop ruft die Datei über die konfigurierte Verbindung ab und stellt sie als Session-Datei im Chat bereit. Dein Browser muss SonoBin dafür nicht erreichen. Der SonoBin-Zugang braucht Administratorrechte; in SonoBin muss `SONOBIN_MCP_PUBLIC_BASE_URL` gesetzt sein, damit der Server ein Download-Ticket ausstellt. Das Ticket bleibt in MatoLoop und erscheint nicht im Chat.

Für SonoBin gelten die [Tool-Kategorien von MCP](#mcp-server-integrieren). Beim Download prüft MatoLoop zusätzlich die Berechtigungen zum Speichern und Bereitstellen der Session-Datei.

## Support mit tbs.Desk

Teste und aktiviere die persönliche Verbindung. Sie stellt den **Support-Assistent** und die tbs.Desk-App bereit. Der Agent sucht anhand eines Kundenhinweises oder aktiven Anrufs passende Kunden. Wähle den Kunden aus dem Ergebnis; Ticketzugriff wird auf ihn begrenzt.

## Projekte mit OpenCode verbinden

1. Lege die persönliche OpenCode-Verbindung an; ein MatoLoop-Computer ist dafür nicht nötig.
2. Öffne ein Projekt und wähle **Control Center > OpenCode > OpenCode verbinden**, dann Server, erkanntes Projekt und Arbeitsverzeichnis.
3. Wähle unter **OpenCode > Modelle** getrennte Analyse- und Ausführungsmodelle. **OpenCode-Standard** übernimmt die Modellvariante; andere angebotene Reasoning-Varianten gelten für das gewählte Modell.
4. Beauftrage im Projektchat Analyse und Planung. OpenCode untersucht das Repository schreibgeschützt; MatoLoop speichert daraus den Plan.
5. Wähle den gewünschten Plan und reihe ihn in die Ausführungswarteschlange ein.

Die Bindung kann bis zum ersten gespeicherten Plan geändert oder getrennt werden. Die Dateiansicht ist schreibgeschützt. Pro Projekt läuft höchstens eine Ausführung. Externe OpenCode-Aktivität oder ein unklarer Ausgang pausiert die Warteschlange; prüfe vor dem Fortsetzen den tatsächlichen Arbeitsbaum. Freigaben erscheinen mit **Einmal erlauben**, **Immer erlauben** oder **Ablehnen**.

## 3D-Modelle mit OpenSCAD erstellen

Der Docker-Computer enthält OpenSCAD bereits; native Linux-Computer benötigen eine Installation. Lege eine Verbindung an, wähle den Computer und übernimm den Binary-Pfad mit **Erkennen**. Der Test prüft auch ein begrenztes Rendering.

Beschreibe im Chat das Modell mit Abmessungen und Randbedingungen. Neue Dateien liegen standardmäßig in der Session-Ablage; vorhandene Computerprojekte können ausdrücklich gewählt werden. Der Agent rendert und prüft Diagnosen, Abmessungen, Topologie und Ansichten. Ohne bildfähiges Modell oder **Einstellungen > Modelle & Nutzung > Standardmodelle > Bildanalyse** bleibt das Ergebnis visuell ungeprüft.

Unter **Dateien** wechselst du bei unterstützten `.scad`-Dateien zwischen Quelle und 3D-Ansicht und exportierst ausdrücklich STL. Vorschaugeometrie und Prüfbilder sind temporär; STL-Exporte werden dauerhaft gespeichert. Rendering zählt als Schreiben und benötigt standardmäßig Zustimmung.

!!! warning "Keine Garantie für Druckbarkeit oder Festigkeit"
    Ein erfolgreicher Render und eine Sichtprüfung beweisen weder verdeckte Geometrie noch Passung, Wandstärke, Festigkeit oder Druckbarkeit. OpenSCAD arbeitet mit den Betriebssystemrechten des Agents, nicht in einer OS-Sandbox. Große Modelle können nur zum Download verfügbar sein.

## MCP-Server integrieren

Mit dem Gruppenrecht **Eigene MCP-Server verwalten** richtest du eigene Server unter **Einstellungen > Integrationen > MCP-Server** ein. Für einen lokalen Server brauchst du zusätzlich Zugriff auf den Computer. Administratoren verwalten gemeinsame Server unter **Administration > Integrationen > MCP-Server**. Auch ohne das Recht für eigene Server kannst du dich an einem für deine Gruppe freigegebenen gemeinsamen Server anmelden.

Für entfernte Server wird Streamable HTTP ohne Anmeldung, mit Bearer-Token oder OAuth unterstützt; lokale Programme verbindest du über **Auf Computer (stdio)**. HTTP überträgt Zugangsdaten unverschlüsselt; verwende außerhalb eines vertrauenswürdigen Netzes HTTPS.

MatoLoop übernimmt für neu erkannte Tools ohne Rückfrage die Serverhinweise: ausdrücklich nur lesende Tools erhalten **Lesen**, ausdrücklich nicht nur lesende und destruktive Tools **Löschen**, alle anderen **Schreiben**. Beim Aktualisieren bleiben die erstmalige Einstufung und deine Änderungen für gleichnamige Tools erhalten. Ein fehlgeschlagener Abruf erhält den vorherigen Katalog. Ältere Tools ohne gespeicherte Einstufung behalten **Schreiben**.

!!! warning "Prüfe die Einstufung, bevor du den Server nutzt"
    Ein Server kann eine Änderung fälschlich als reinen Lesezugriff ausweisen. Je nach Freigabevorgabe kann das Tool dann ohne Rückfrage laufen. Verbinde nur vertrauenswürdige Server. Wähle **Berechtigungen > Standard für diese Integration**, klappe das Tool auf und ändere **Tool-Kategorie** für alle Profile. **Vertrauliche Daten lesen** ist nur manuell wählbar. **Automatisch** stellt die erste Einstufung wieder her. Speichere die Verbindung. Eigene Freigaberegeln bleiben bestehen.

### Tool-Ergebnisse weiterverwenden

Bitte etwa darum, eine Datei über einen temporären Link direkt in der Session abzulegen oder ein großes JSON-Ergebnis in eine Datei zu schreiben. MatoLoop kann erkannte Zugangsdaten und signierte URLs innerhalb des laufenden Auftrags als geschützte Verweise weiterreichen. Du musst sie nicht in den Chat kopieren. Der direkte Download akzeptiert HTTPS ohne Weiterleitung und prüft das Netzwerkziel sowie die Schreibrechte. Produktadapter wie SonoBin richtest du im eigenen Produktbereich ein.

Innerhalb derselben Verbindung gelten die normalen Tool-Rechte. Bei einer anderen Verbindung fragt MatoLoop standardmäßig nach und zeigt dir Quelle, Empfänger und Zielfeld. **Die Zielintegration erhält den echten Wert.** Eine passende Freigabe gilt nur für diesen Wert, diese Verbindungen und dieses Zielfeld des Tools. Ein neuer Wert oder ein anderer Empfänger braucht eine eigene Freigabe. Die Erlaubnis für den eigentlichen Tool-Aufruf bleibt erforderlich.

Unter **Agent > Geschützte Tool-Ergebnisse an andere Integrationen weitergeben** kannst du das Verhalten ändern. **Automatisch** erlaubt auch neue Übergaben ohne Rückfrage. **Deaktiviert** sperrt sie auch bei vorhandener Freigabe. Ein abgelaufener Verweis erfordert einen neuen Abruf.

Die Erkennung ist keine Garantie für unbekannte Formate. Die Kategorie bestimmt, ob ein Aufruf erlaubt ist, nicht, welche Felder vertraulich sind. Prüfe bei Shell-Freigaben besonders das Ziel: Der gestartete Prozess erhält den echten Wert und kann ihn weitergeben.

### Ein lokales Programm über stdio verbinden

Wähle den verbundenen Computer im Chat und bitte ausdrücklich um die Einrichtung, etwa „Richte SolidCraft MCP auf diesem Computer ein“. Der Agent sucht zuerst nach einer bestehenden Verbindung. Für eine neue Verbindung muss das Programm bereits installiert sein. Prüfe und bestätige Computer, Programm, Argumente und Arbeitsverzeichnis in der Freigabe: Zur Tool-Erkennung wird das Programm mit den Betriebssystemrechten des Agents gestartet. Nach erfolgreicher Erkennung stehen die Tools ab der nächsten Nachricht im selben Chat zur Verfügung, sofern die Berechtigungen passen. Zum Ändern oder Löschen einer Verbindung nutze **Einstellungen > Integrationen > MCP-Server**. Schlägt die Erkennung fehl, bleibt die Verbindung gespeichert; prüfe dort die Angaben und wähle **Tools aktualisieren**.

Alternativ richtest du die Verbindung in den Einstellungen ein:

1. Lege einen MCP-Server an und wähle als Verbindung **Auf Computer (stdio)** sowie deinen verbundenen Computer.
2. Trage den absoluten Pfad zur ausführbaren Datei und ein absolutes Arbeitsverzeichnis auf diesem Computer ein. Das Programm muss dort bereits installiert sein.
3. Gib Argumente als JSON-Liste von Zeichenketten an, etwa `["--mode", "stdio"]`; ohne Argumente verwende `[]`. Wähle **Variable oder Secret verknüpfen**, um einen vorhandenen Eintrag aus **Variablen & Secrets** einem Namen wie `API_TOKEN` zuzuordnen. Gib geheime Werte weder in die Argumentliste noch ins JSON-Feld für Umgebungsvariablen ein.
4. Speichere die Verbindung. Das startet noch keinen Prozess. Wähle anschließend **Tools aktualisieren**, um den Katalog einzulesen. Dafür läuft ein eigener kurzlebiger Prozess, der nach Abschluss oder Fehler beendet wird. Aktualisiere den Katalog nach Änderungen an der Programmkonfiguration erneut.
5. Wähle im Chat denselben Computer und prüfe Tool-Verfügbarkeit und Berechtigungen. Erst ein erlaubter Tool-Aufruf startet den Chat-Prozess; weitere Aufrufe derselben Verbindung im selben Chat verwenden ihn weiter. Andere Chats haben eigenen Prozesszustand.

Änderst du einen verknüpften Wert, startet der nächste Tool-Aufruf den Prozess mit dem neuen Wert neu. Sichere vorher ungespeicherte Arbeit. Löschst du den Eintrag, sind Aufrufe erst wieder möglich, wenn du die Verknüpfung änderst oder entfernst.

Bitte im Chat direkt um die gewünschte Aktion, etwa „Erstelle mit SolidCraft ein Modell“. Fehlt die Verbindung, soll der Agent dir die Einrichtung im Chat anbieten. Fehlt eine Berechtigung, soll er den Grund nennen, statt den Server selbst per Shell zu starten. Eine ausdrücklich angeforderte CLI-Nutzung hat eigene Berechtigungen.

Mit einem aktuellen MatoLoop Agent bleibt der Prozess auch in Pausen erhalten. Für Start und Aufrufe gelten weiter Zeitlimits. Ein gleichzeitiger zweiter Aufruf im selben Chat und auf derselben Verbindung wird als beschäftigt gemeldet und nicht ausgeführt. Pro Computer sind höchstens **vier MCP-Prozesse** möglich, einschließlich der Katalogabfrage. Beende nicht mehr benötigte Prozesse unter **Aktive Sitzungen**, sobald kein Aufruf mehr läuft. Beende dort auch die Prozesse, bevor du die Verbindung löschst oder auf einen anderen Computer verschiebst.

!!! warning "Flüchtiger Zustand und lokale Zugriffsrechte"
    Sichere oder exportiere wichtige Arbeit ausdrücklich vor längeren Pausen oder dem Schließen einer Sitzung. Prozesszustand ist flüchtig; automatisches Speichern ist nicht garantiert. Das Programm läuft mit den Betriebssystemrechten des Agents, nicht in einer Sandbox. Timeout und Prozesslimit sind keine RAM-Quote; verwende für stärkere Isolation einen passend eingeschränkten Betriebssystembenutzer, Container oder eine VM.

### Mit OAuth anmelden

1. Prüfe die öffentliche Adresse unter **Administration > Allgemein > Grundeinstellungen**; sie muss den Ursprung ohne Pfad enthalten.
2. Wähle **Verbinden** oder bei einem freigegebenen Server **Mit Konto verbinden**. Lass die MCP-Einstellungen geöffnet.
3. Wähle **Anmeldung öffnen** und bestätige die Anmeldung beim Anbieter im Browser.
4. Kehre zur ursprünglichen App oder zum ursprünglichen Tab zurück. MatoLoop schließt die Anmeldung automatisch ab.

Bei einer privaten Instanz kann das MatoLoop Relay die öffentlichen Client-Metadaten für Anbieter mit URL-basierter Client-ID bereitstellen. Dein Browser muss MatoLoop für die Rückleitung erreichen; die Instanz selbst muss dafür nicht öffentlich sein. Der Anbieter muss die Kombination aus öffentlicher Client-ID und deiner Rückleitungsadresse akzeptieren. Ausdrücklich eingetragene Client-IDs haben Vorrang.

#### Ein privates MatoLoop mit dem Relay verbinden

1. Starte den [Relay-Stack](https://github.com/devmato/mato-loop/tree/develop/deploy/matoloop-relay) mit eigener HTTPS-Adresse. Verwende nur ein Relay unter deiner Kontrolle: Es verarbeitet die aktivierten Webhooks und gegebenenfalls Teams-Zugangsdaten.
2. Lege für OAuth die HTTPS-Adresse von MatoLoop in den Grundeinstellungen oder in `MATO_LOOP_PUBLIC_BASE_URL` fest. Starte in der [Relay-Konsole](betrieb-und-datensicherung.md#separates-relay-bereitstellen) `matoloop-relay pair` und lass sie geöffnet.
3. Öffne **Administration → Kommunikation → Relay**, gib die angezeigte HTTPS-Adresse des Relays und den Einmalcode ein und aktiviere **OAuth-Clientmetadaten für MCP**. Wähle **Relay koppeln**. MatoLoop testet die Verbindung und synchronisiert die Einstellungen automatisch.
4. Das Relay veröffentlicht die Rückleitungsadresse unter `/mcp/oauth/client-metadata`, nicht die Zugangsdaten. Die OAuth-Anmeldung erfolgt weiterhin im Browser. Nach einer Änderung der MatoLoop-Adresse kannst du mit **Testen und synchronisieren** den nächsten automatischen Abgleich vorziehen.

Beim Trennen wird der Zugriff des Servers widerrufen. **Alle über dieses Relay eingerichteten Webhooks und ausstehenden Zustellungen werden entfernt**, lokale Webhooks bleiben bestehen. MatoLoop pausiert die verwalteten Teams-Kopplungen. Starte für die nächste Kopplung erneut `matoloop-relay pair`.

Ist das Relay dauerhaft nicht erreichbar, wähle nach dem fehlgeschlagenen Verbindungsversuch **Relay nur lokal vergessen**. Damit entfernst du die Kopplung und die zugehörigen Webhooks nur in MatoLoop. **Das Relay kann weiterhin Daten empfangen.** Sperre den öffentlichen Zugang, widerrufe betroffene Zugangsdaten und entferne den alten Relay-Datenbestand auf dem Host, bevor du das Relay neu einrichtest.

Administratoren können unter **OAuth-Anmeldung je Benutzer** einen Server zentral konfigurieren. Endpoint, Client-ID, Client-Secret und die Tool-Berechtigungen gehören dann zur globalen Verbindung. Die Zugangs- und Erneuerungs-Token gehören dagegen dem jeweiligen Benutzer. Nach dem Speichern führt zuerst ein Administrator **Mit Konto verbinden** aus; dabei prüft MatoLoop Endpoint und Tool-Katalog. Danach sieht jeder berechtigte Benutzer den Server in seinen MCP-Einstellungen und wählt einmal **Mit Konto verbinden**. **Abmelden** entfernt nur dessen eigenen OAuth-Zugang; der globale Server und die Anmeldungen anderer Benutzer bleiben bestehen.

Diese Variante ist für Remote-Dienste mit benutzerspezifischen Rechten vorgesehen. Eine normale globale OAuth-Verbindung verwendet weiterhin ein einziges gemeinsames Konto und darf nicht für unterschiedliche Benutzerrechte eingesetzt werden.

Der Server muss MCP-Authentifizierungsmetadaten und Bearer-Zugriff unterstützen; Browser-SSO allein reicht nicht. Ein vorregistrierter Client benötigt `<ursprung>/api/mcp/oauth/callback`. Nach Ablauf oder Backend-Neustart starte den Anmeldeversuch erneut. Gespeicherte Verbindungen bleiben erhalten; nach abgelehnter Token-Erneuerung ist eine neue Anmeldung nötig. Tool-Aufrufe werden nicht automatisch wiederholt.
