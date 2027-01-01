# Provider und Modelle

## Tokenverbrauch ansehen

Unter **Einstellungen > Modelle & Nutzung > Tokenverbrauch** siehst du deinen gemeldeten Verbrauch. Unter **Administration > Nutzung & Limits > Tokenverbrauch** sehen Administratoren den Verbrauch aller Konten. Filtere nach Zeitraum, Provider, Modell oder Zweck; Administratoren können zusätzlich nach Benutzer filtern. Die Tabellen lassen sich nach ihren Spalten sortieren. Die Erfassung beginnt mit der Einführung dieser Funktion; ältere Anfragen werden nicht nachgetragen.

Wähle unter **Zeitraum** **Heute** für den Verbrauch seit Mitternacht oder **Datum auswählen** für einen einzelnen Kalendertag. Maßgeblich ist die Zeitzone deines Browsers. Dieselbe Auswahl findest du bei Providern mit Verbrauchsdaten unter **Verbrauch & Kosten**. Die Zeiträume von 7, 30 und 365 Tagen zählen dagegen vom Abfragezeitpunkt zurück.

MatoLoop speichert je Modellversuch Nutzer, Zeitpunkt, Provider, Modell, Zweck und gemeldete Tokenzahlen, aber keine Prompts oder Antworten. Dazu gehören Chat, Memory, Titel und Modelltests sowie Modellanfragen zur Kontext- und Medienanalyse. Wiederholungen zählen als eigene Versuche. Fehlende Eingabe- oder Ausgabewerte und unvollständige Versuche erscheinen als unbekannt; ausgewiesene Summen können daher unvollständig sein. Ein abgebrochener Stream kann Token verbraucht haben, ohne Zahlen zu liefern.

Session-Löschung entfernt die Verbrauchsdaten nicht; beim Löschen des Benutzerkontos werden sie gelöscht. Bildgenerierung, separate Sprachdienste, Realtime und Embeddings sind nicht vollständig erfasst. Token sind keine Kosten und erlauben keinen direkten Vergleich unterschiedlicher Modelle. Budgets werden nicht durchgesetzt.

Frag im Chat zum Beispiel: „Wie viele Tokens hat diese Session verbraucht und wie viel Kontingent ist noch übrig?“ Der Agent soll `get_usage` nur auf deine Bitte oder auf Anweisung im aktiven Agentenprofil aufrufen. Das Tool zeigt das geschätzte Eingabebudget der letzten Modellanfrage und den gemeldeten Verbrauch abgeschlossener Modellaufrufe der Session. Direkte Subagenten sind in der Summe enthalten; die bis zu zehn zuletzt aktiven werden zusätzlich einzeln ausgewiesen.

Für eine Auswertung über alle Sessions frag zum Beispiel: „Wie viele Tokens habe ich in den letzten 7 Tagen je Modell verbraucht?“ Bei `scope=account` fragt MatoLoop standardmäßig nach deiner Freigabe. Eine Session-Freigabe gilt nur für den gewählten Zeitraum: die letzten 7, 30 (Standard) oder 365 Tage oder den gesamten erfassten Verlauf. Der Agent erhält nur deine eigenen Summen, auch wenn du Administrator bist. Die Aufschlüsselung zeigt bis zu 50 Kombinationen aus Provider, Modell und Zweck mit den meisten Aufrufen. Die Gesamtsumme umfasst auch die übrigen Aufrufe.

Bei beiden Abfragen erhält der Agent, soweit für dich sichtbar, den letzten gespeicherten Kontingentstand des aktiven Providers mit Messzeitpunkt. Bei einem instanzweit verbundenen Provider sehen nur Administratoren dieses gemeinsame Kontingent. Es ist kein persönlicher Verbrauchswert. Das Tool fragt den Provider nicht erneut ab und lässt abgelaufene Limitfenster weg.

## Provider verwalten

Unter **Administration > Provider > Verwaltung** legen Administratoren gemeinsame Verbindungen an und verwalten deren Modelle. Mit dem [Gruppenrecht](betrieb-und-datensicherung.md#zugriffe-uber-gruppen-steuern) **Eigene Provider verwalten** richtest du unter **Einstellungen > Modelle & Nutzung > Provider** deine eigenen Provider ein. Deine Gruppe regelt den Zugriff auf gemeinsame Provider und das Festlegen eigener [Standardmodelle](#standardmodelle-und-sessionvorlagen) unabhängig davon.

Aktiviere pro Chatmodell **Skriptmodus erlauben (experimentell)**, wenn das Modell vorhersehbare, aufeinander aufbauende Tool-Schritte per JavaScript bündeln darf. Für einzelne oder unabhängige Schritte sind direkte Aufrufe vorgesehen. Rückfragen und geschützte Eingaben bleiben immer direkt. Jeder Schritt nutzt die bestehenden Freigaben und bleibt im Verlauf sichtbar. Bei einem Fehler, einer Ablehnung oder einem Abbruch bleiben bereits ausgeführte Änderungen bestehen.

### Modell automatisch wählen lassen

Mit **MatoLoop Adaptive** wählst du im Chat ein virtuelles Modell. Vor jedem neuen Auftrag bestimmt MatoLoop einmal, welches deiner direkten Modelle antwortet. An der Antwort siehst du das tatsächlich verwendete Modell. Während der Bearbeitung wechselt Adaptive nicht automatisch die Stufe.

1. Richte zuerst die direkten Chatmodelle ein. Für die drei Zielstufen brauchst du Modelle mit Tool-Unterstützung. Persönliche Provider können auch gemeinsame Modelle verwenden, gemeinsame Provider nur gemeinsame Modelle.
2. Wähle **Provider hinzufügen > MatoLoop Adaptive**. Vergib einen Namen und lege die Datenschutzvorgaben für die zugehörigen Modelle fest. Adaptive braucht keinen eigenen API-Key.
3. Wähle **Modell hinzufügen** und vergib einen Anzeigenamen. Wähle als **Klassifikationsmodell** ein direktes Chatmodell oder ein [Entscheidungsmodell](#entscheidungsmodell-einrichten). **Auch dieser Anbieter erhält frühere Aufträge und Antworten**, selbst wenn du sie mit einem anderen Modell erarbeitet hast. Nur Chatmodelle prüfen eine mittlere Einstufung ein zweites Mal.
4. Belege **Schnell**, **Gründlich** und **Experte**. Du kannst dasselbe Modell mit unterschiedlichen Reasoning-Stufen verwenden. Bei unklarem Bezug verwendet Adaptive **Gründlich**. Für eine andere Kombination oder einen anderen Klassifikator kannst du ein weiteres Modell anlegen.
5. Wähle das virtuelle Modell im Chat, in einer Sessionvorlage oder als Standardmodell. **Jedes der drei Ziele kann den erhaltenen Sessionverlauf bekommen.** Bei aktiver Modelltrennung gilt die Vorauswahl nur dann als privat, wenn Provider, Klassifikator und alle Ziele privat sind. Für neue Zugriffe im laufenden Auftrag müssen der virtuelle Provider und das gewählte Chatmodell privat sein, damit private Rechte gelten.

Das Klassifikationsmodell erhält den aktuellen Auftrag (höchstens 8.192 Zeichen) und bis zu fünf abgeschlossene Dialogwechsel derselben Session (zusammen höchstens 4.000 weitere Zeichen). Dazu zählen auch mitkopierte Dialoge und Korrekturen, die du während des jeweiligen Auftrags gesendet hast. So kann sich „setz das um“ auch in einer Sessionkopie auf den zuletzt vorgeschlagenen Plan beziehen.

Neuere Dialogwechsel haben Vorrang. Ist schon der letzte zu lang, verwendet MatoLoop nach Möglichkeit Anfang und Ende. Anhänge, Tool-Ergebnisse, interne Überlegungen und Erinnerungen werden nicht separat mitgeschickt. Angaben daraus können aber im Antworttext stehen.

Unter **Tokenverbrauch** findest du die **Adaptive-Klassifikation** getrennt von den Chatantworten. Fehlt ein Ziel oder schlägt die Einstufung fehl, verwendet MatoLoop kein Ersatzmodell. Prüfe die Zuordnungen und Reasoning-Stufen oder wähle direkt ein Chatmodell. Für **Memory / Dreaming** brauchst du ein direktes Modell, wenn dein Standardmodell virtuell ist.

### Entscheidungsmodell einrichten

Ein Entscheidungsmodell bewertet mit einer einzigen Auswahlfrage, welche Stufe dein Auftrag braucht. Es dient nur als Klassifikator, nicht als Chatmodell oder Zielstufe. Es hat keine Reasoning-Auswahl. Der Server muss `POST /v1/systemone` mit `choice`-Fragen und Wahrscheinlichkeiten unterstützen. Eine normale Chat-API allein reicht nicht.

Ab 20 % für **Experte** wählt Adaptive diese Stufe, auch wenn eine andere höher bewertet ist. Andernfalls wählt es **Schnell** erst ab 65 % für diese Stufe. In allen übrigen Fällen nutzt es **Gründlich**.

- **Lemonade:** Installiere das Modell auf dem Server mit den Labels `classification` und `systemone`. Synchronisiere in MatoLoop die Modelle und aktiviere den erkannten Eintrag **Entscheidungsmodell**.
- **OpenAI-kompatibel:** Verwende die Basis-URL bis einschließlich `/v1` und synchronisiere die Modelle. Fehlt eine explizite Fähigkeitsliste, erkennt MatoLoop auch `decisions` als alleinige Ausgabemodalität. Ist der Eintrag noch als Chatmodell aufgeführt, wähle unter **Modellfähigkeiten** nur **Entscheidungsmodell**. Diese Auswahl ersetzt alle anderen Fähigkeiten. Aktiviere das Modell.

Prüfe am Modell **Schutz von Kennungen und Secrets** und bei aktiver Modelltrennung das **Vertrauenslevel**. Beim Wechsel vom Chat- zum Entscheidungsmodell bleiben eigene Werte erhalten. Mit **Provider übernehmen** verwendest du wieder den jeweiligen Providerwert.

Wähle den Eintrag danach bei **MatoLoop Adaptive** als **Klassifikationsmodell**. Bei einer abgeschnittenen oder ungültigen Entscheidung stoppt die Anfrage, ohne auf ein anderes Modell auszuweichen.

### ChatGPT Codex

MatoLoop zeigt einen einmaligen Gerätecode und die ChatGPT-Anmeldeseite. Bestätige ihn mit einem geeigneten Konto. OAuth-Zugangsdaten werden verschlüsselt gespeichert; ein lokaler Callback-Port ist nicht nötig. Danach können Modelle synchronisiert werden.

Wähle für ein weiteres Konto erneut **Provider hinzufügen > ChatGPT Codex**. Vergib einen eigenen Namen, damit du die Zugänge in der Modellauswahl und in der Statuszeile auseinanderhalten kannst. Du kannst einen Eintrag ohne Neuanmeldung umbenennen. **Verbindung trennen** betrifft nur den bearbeiteten Eintrag.

Öffne unter **Einstellungen > Modelle & Nutzung > Provider** im Aktionsmenü des verbundenen Providers **Verbrauch & Kosten**. Der Dialog zeigt die verbleibende Codex-Kontoquote und die Reset-Zeiten der gemeldeten Limitfenster. Das 5-Stunden-Fenster wird bei Pro-Tarifen nicht angezeigt. Für ein instanzweit verbundenes Konto ist die Quote nur für Administratoren sichtbar, unter **Administration > Provider > Verwaltung** oder in der Composer-Statuszeile.

Bis zum Reset zeigt die Statuszeile den zuletzt gemeldeten Kontingentwert. Der Tooltip des jeweiligen Limits zeigt den nächsten Reset in deiner lokalen Zeit, sofern er bekannt ist. Fehlt ein Kontingentwert, zeigt die Statuszeile einen leeren Balken und „–“. Im Quotendialog kannst du mit **Aktualisieren** neu abfragen und den Zeitpunkt des letzten bekannten Stands einsehen.

**Fast** und **Ultrafast** erscheinen als eigene Modelle, zum Beispiel **GPT-6.1 Sol Fast**. Fast folgt dem Codex-Katalog; für GPT-6 Astra, GPT-6.1 Sol sowie GPT-6.2 Astra und Sol wird Ultrafast auch angeboten, wenn der Katalog diesen Modus nicht aufführt. Synchronisiere und aktiviere die gewünschten Varianten; die Reasoning-Stufe wählst du weiterhin unabhängig davon. Bestehende Modelle werden nicht umgestellt. Ob die Ausführung erlaubt ist und wie viel Kontingent oder Guthaben sie verbraucht, hängt von deinem ChatGPT-Tarif und den Workspace-Freigaben ab.

### GitHub Copilot (Abonnement)

Nutze dein bestehendes GitHub-Copilot-Abo ohne Copilot SDK, Copilot CLI oder GitHub Models. MatoLoop führt Tool-Aufrufe weiterhin selbst aus und verwaltet die Freigaben.

**Vor der Einrichtung:** MatoLoop nutzt eine direkte Modell-Schnittstelle, die GitHub nicht als öffentliche, unterstützte API dokumentiert. Sie kann sich ändern oder ausfallen. GitHub rechnet die Nutzung nach deinem Copilot-Tarif ab, bei Business und Enterprise über [GitHub AI Credits](https://docs.github.com/en/copilot/concepts/billing-and-usage/organizations-and-enterprises/billing). Wenn du Copilot über eine Organisation nutzt, kläre bei deinem Org-Admin, ob deren Richtlinien diese Nutzung erlauben.

1. Erstelle auf GitHub einen [Fine-grained Personal Access Token](https://github.com/settings/personal-access-tokens/new). Wähle dein persönliches Konto als Ressourceninhaber und füge unter den Kontoberechtigungen **Copilot Requests** hinzu. Der Token braucht für MatoLoop keinen Zugriff auf private Repositorys.
2. Wähle in den Provider-Einstellungen **GitHub Copilot**, füge den Token ein und speichere. Richte dein persönliches Abo möglichst als persönlichen Provider ein, damit es nicht von anderen Personen in der Instanz genutzt wird.
3. Synchronisiere die Modelle und aktiviere das gewünschte Modell. Welche Modelle verfügbar sind und wie viel Kontingent du hast, hängt von deinem Abo und den Richtlinien deiner Organisation ab.

Für Responses-Modelle zeigt MatoLoop die von Copilot gemeldeten **Reasoning-Stufen** an. Synchronisiere bereits eingerichtete Copilot-Modelle erneut, damit die Auswahl verfügbar wird. Ohne eigene Auswahl gilt der Providerstandard.

MatoLoop unterstützt synchronisierte Modelle mit Tool-Aufrufen über Chat Completions oder Responses; Modelle, die nur das Anthropic-Messages-Protokoll anbieten, werden nicht angezeigt. Bei Responses kann MatoLoop verschlüsselte Reasoning-Daten wiederverwenden, solange dieselbe Provider-, Modell- und Zugangsbindung gilt. Lehnt der Endpunkt diese Daten ab, versucht MatoLoop die Anfrage ohne sie erneut.

Bei **ChatGPT Codex** und **GitHub Copilot** ist **WebSocket verwenden** pro Provider standardmäßig aktiv. Unterstützte Modelle können eine Verbindung wiederverwenden und nur Änderungen senden. Schalte die Option aus, um ab der nächsten Modellanfrage HTTP-Streaming zu verwenden. Ist WebSocket für diesen Provider-Typ instanzweit deaktiviert, hat diese Sperre Vorrang.

Die Composer-Statuszeile zeigt den Verbrauchswert der aktuellen Session in US-Dollar; im Tooltip siehst du die von Copilot gemeldeten **AI Credits**. Unter **Verbrauch & Kosten** im Provider-Aktionsmenü steht die Summe für den gewählten Zeitraum ebenfalls in US-Dollar, darunter die Credits. Ein Credit entspricht einem US-Cent. Der Betrag umfasst nur in MatoLoop erfasste Aufrufe und zeigt weder die GitHub-Rechnung noch dein restliches Kontingent.

Fehlende Credit-Angaben, etwa für ältere Aufrufe, erkennst du in der Statuszeile am Info-Symbol. Der Dialog nennt die Anzahl fehlender Aufrufe. Liegen für keinen Aufruf Credit-Angaben vor, erscheint kein Dollarbetrag.

### Anthropic (API-Key)

Wähle unter **Provider hinzufügen** die Option **Anthropic**, hinterlege einen API-Key aus der Anthropic Console und synchronisiere die Modelle. Die Verbindung nutzt direkt die Claude Messages API, kein Claude-Abonnement.

Prompt-Caching ist automatisch aktiv. Anthropic kann unveränderte Teile einer Anfrage für fünf Minuten zwischenspeichern. Das Schreiben in den Cache kostet mehr als normaler Input, ein Treffer weniger. Die Session-Statistik zeigt gelesene und geschriebene Cache-Tokens getrennt. Bei kurzen Anfragen, geänderten Tools oder abgelaufenen Cache-Einträgen kann ein Treffer ausbleiben.

Die Composer-Statuszeile zeigt die geschätzten API-Kosten dieser Session in US-Dollar für den ausgewählten Anthropic-Provider, auch über Modellwechsel hinweg. Öffne im Provider-Aktionsmenü **Verbrauch & Kosten**, um die Summe für einen Zeitraum zu sehen. Bei instanzweiten Providern umfasst diese Übersicht den erfassten Verbrauch aller Nutzer und ist nur für Administratoren sichtbar.

Die Schätzung verwendet [Anthropics Listenpreise](https://platform.claude.com/docs/en/about-claude/pricing) und die von MatoLoop erfassten Modellanfragen. Sie enthält keine Nutzung außerhalb von MatoLoop und berücksichtigt keine individuellen Rabatte. Aufrufe ohne berechenbare Werte fehlen in der Summe. Das Info-Symbol am Betrag erklärt den Hinweis; der Dialog weist die Anzahl fehlender Aufrufe separat aus.

### OpenAI API

Wähle **OpenAI API** für einen direkten API-Zugang mit Schlüssel, nicht **ChatGPT Codex** für die Anmeldung mit einem ChatGPT-Konto. Die Vorlage setzt die Basis-URL auf `https://api.openai.com/v1` und wählt **Responses API** vor. Du kannst stattdessen **Chat Completions** wählen.

In der Chat-Statuszeile siehst du die geschätzten API-Kosten der Session für diesen Provider. Öffne im Provider-Aktionsmenü **Verbrauch & Kosten** für die Summe im gewählten Zeitraum. Bei gemeinsamen Providern sehen nur Administratoren diese Übersicht für alle Nutzer.

MatoLoop schätzt den Betrag in US-Dollar aus den hier erfassten Tokenzahlen und den hinterlegten [OpenAI-Standardpreisen](https://developers.openai.com/api/docs/pricing/). Die Schätzung berücksichtigt gemeldete Cache-Treffer, Cache-Schreibvorgänge und modellabhängige Preise für lange Anfragen. Sie ist keine Rechnung. Anfragen ohne bekannte Modellpreise oder ausreichende Verbrauchsdaten fehlen in der Summe und werden als unvollständig ausgewiesen. Für ChatGPT-Abos und andere kompatible Server gelten diese Preise nicht.

Für [Sprachgespräche](anhaenge-und-medien.md#echtzeit-sprachgesprache) mit GPT-Realtime reicht dein vorhandener API-Key. Du brauchst weder einen zweiten Provider noch ein zusätzliches Chatmodell für die Sprachsteuerung.

1. Klicke bei **OpenAI API** auf **Modelle aktualisieren** und aktiviere ein Modell mit **Echtzeit-Sprache**, z. B. `gpt-realtime-2.1`. Dein API-Projekt muss Zugriff darauf haben.
2. Wähle unter **Standardmodelle** das Agentenprofil **Standard**. Wähle im Feld **Echtzeit-Sprachmodus** das Modell und klicke auf **Speichern**. Dieselbe Liste enthält verfügbare Azure-Modelle und interne Sprachstacks.
3. Starte das Gespräch im Chat mit der Headset-Taste. OpenAI erhält dabei dein Mikrofon-Audio und begrenzten Gesprächskontext. Deine Stimme lässt sich nicht textlich pseudonymisieren. Für Audio, Transkription und Modellaufrufe können Kosten anfallen.

Optional kannst du beim Provider das Modell bearbeiten und eine andere **Realtime-Stimme** auswählen. Unter **Erweitert** kannst du das **Transkriptionsmodell** ändern. Voreingestellt sind `marin` und `gpt-4o-mini-transcribe`.

### DeepSeek

Wähle **Benutzerdefiniert** mit `https://api.deepseek.com` oder `https://api.deepseek.com/v1` für **Chat Completions** oder **Responses API**. Für **Anthropic Messages** verwende `https://api.deepseek.com/anthropic/v1`.

Die Chat-Statuszeile zeigt die geschätzten Kosten der Session in US-Dollar. Unter **Verbrauch & Kosten** im Provider-Aktionsmenü siehst du die Summe für den gewählten Zeitraum. Bei gemeinsamen Providern ist diese Übersicht nur für Administratoren sichtbar.

MatoLoop verwendet die hinterlegten [DeepSeek-Listenpreise](https://api-docs.deepseek.com/quick_start/pricing/) für Flash und V4 Pro, die gemeldeten Cache-Treffer und den Startzeitpunkt jeder Anfrage. Die Schätzung berücksichtigt Haupt- und Nebenzeiten einschließlich der chinesischen Feiertage für 2026 und 2027. Fehlen Preise oder Tokenangaben, ist die Summe als unvollständig markiert. Sie ist keine Rechnung.

### MiniMax

1. Wähle **Provider hinzufügen > MiniMax** und trage deinen API-Key ein. Für neue Verbindungen ist **Anthropic Messages** voreingestellt. **Chat Completions** und **Responses API** verwenden einen anderen Pfad beim selben Anbieter. Die Vorlage passt die URL beim Wechsel an. Eine vorhandene Verbindung mit `https://api.minimax.io/v1` kannst du weiterverwenden, ohne das Protokoll zu wechseln.
2. Synchronisiere die Modelle und aktiviere die gewünschten Einträge. Für **MiniMax-M4**, **MiniMax-M4-Highspeed** und **MiniMax-M3.1-Flash** gibt es fünf Reasoning-Stufen von **Niedrig** bis **Maximum** (Standard). Ergänze bei Bedarf **Bild** und **Video** unter **Eingabemodalitäten**. Für native Videoeingabe nutze **Chat Completions** oder **Anthropic Messages**.
3. Für Bilder und Videos ergänzt MatoLoop den Katalog um zunächst inaktive H3-Modelle. Das ist keine Zusage deines Tarifs. Aktiviere ein passendes H3-Image-Modell und wähle es unter **Standardmodelle > Bilder**. Für Videos wähle ein aktiviertes H3-Videomodell unter **Videogenerierung**, nicht unter **Videoanalyse**. Dein Agentenprofil muss das jeweilige Tool erlauben.

Bild- und Videoaufträge verwenden unabhängig vom Chatprotokoll den Schlüssel des gewählten Medienproviders. **Beachte mögliche Kosten:** Prüfe die [Tarifgrenzen und die Nutzung zusätzlicher Credits](https://platform.minimax.io/docs/m-plan/usage-rules). Bei einem unterstützten M-Plan-Schlüssel zeigt MatoLoop die gemeldeten Kontingentfenster an. MatoLoop wechselt nicht selbst zu einem anderen Schlüssel.

Für ein Video beschreibe Motiv und Bewegung. Du kannst ein Startbild, ein Endbild oder beides angeben. Die Bilder gehen direkt an MiniMax; Bildinhalte werden nicht pseudonymisiert. Ohne andere Angaben erstellt das Tool fünf Sekunden in 768P ohne Ton. Bei reiner Texteingabe ist 16:9 voreingestellt, sonst bestimmt das Bild das Format.

MatoLoop wartet im laufenden Chat auf das MP4. Das Zeitlimit beträgt standardmäßig 900 Sekunden. Falls das Tool nach einem Timeout eine Fortsetzungsreferenz erhält, bitte innerhalb von 24 Stunden in derselben Session um Fortsetzung mit unveränderten Eingaben. **Starte nicht vorschnell einen neuen Auftrag:** Auch nach einem Abbruch kann MiniMax die ursprüngliche Generierung abschließen und berechnen. Ohne bestätigte Auftrags-ID ist keine sichere Fortsetzung möglich. Bei H3-Bildern wartet MatoLoop mindestens 600 Sekunden und wiederholt die Generierung nicht automatisch.

### Benutzerdefiniert (OpenAI- oder Anthropic-kompatibel) {#openai-kompatibel}

Verwende eine eigene Basis-URL, einen optionalen API-Schlüssel und **Chat Completions**, **Responses API** oder **Anthropic Messages**. Für Messages endet die Basis-URL mit `/v1`, ohne `/messages`. Die feste Vorlage **Anthropic** ist nur für die direkte Claude-API gedacht. Modelle werden möglichst über `/models` erkannt; bei fehlender Erkennung ist eine manuelle Modell-ID möglich.

MatoLoop übernimmt Eingabemodalitäten aus `input_modalities` oder ersatzweise `architecture.input_modalities`. Synchronisiere bestehende Modelle erneut, um diese Angaben zu aktualisieren. Gufo meldet Bildunterstützung nur mit geladenem Vision-Projektor (`mmproj`); der Modellname allein schaltet sie nicht frei. Für den Alias `gufo-flash-next` stehen mit Chat Completions **Aus**, **Minimal**, **Niedrig**, **Mittel**, **Hoch**, **Sehr hoch** und **Maximum** mit **Sehr hoch** als Standard bereit. Gültige Reasoning-Angaben aus der Modellerkennung haben Vorrang. Video- und Audioeingabe werden nicht aus diesem Alias abgeleitet.

### Azure und OpenAI-kompatible Realtime-Dienste {#azure-openai-realtime-und-openai-realtime}

Der Provider **Realtime** ermöglicht [Echtzeit-Sprachgespräche](anhaenge-und-medien.md#echtzeit-sprachgesprache) über Azure oder OpenAI-Realtime-GA-kompatible Server.
Er ist von Azure Speech und normalen OpenAI-kompatiblen Chatmodellen getrennt.

1. Füge unter **Provider** den Typ **Realtime** hinzu und wähle unter **Dienst** entweder **Azure** oder **OpenAI-kompatibel**. Verwende bei Azure den HTTPS-Ressourcenendpunkt ohne Pfad oder mit `/openai/v1`; für kompatible Server den HTTPS-Endpunkt mit abschließendem `/v1`, beispielsweise `https://api.openai.com/v1` oder `https://voice.example.com/custom/v1`. Es gibt keine Beschränkung auf OpenAI als Anbieter. Der Server muss Realtime-GA mit Client-Secrets, WebRTC-Aufrufen, Controller-Verbindung und Auflegen unterstützen; Chat- oder Transkriptionskompatibilität allein genügt nicht. Bestehende Realtime-Verbindungen erscheinen in derselben Maske; ihr Dienst, ihre Zugangsdaten und Modelle bleiben erhalten. Der Dienst einer gespeicherten Verbindung ist festgelegt.
2. Hinterlege den API-Key im Passwortfeld. MatoLoop speichert ihn verschlüsselt, nicht im Chat. Ohne gültigen Schlüssel ist kein Gespräch möglich. Entra ID wird hier noch nicht unterstützt.
3. Füge das Modell manuell hinzu und aktiviere es. Trage bei Azure unter **Deployment-Name** den Namen deines Realtime-Deployments ein. Der Dienst muss automatische Antworten abschalten und Audio für einzeln übergebene Texte erzeugen können.
4. Wähle unter **Realtime-Stimme** eine unterstützte Stimme oder bestätige eine eigene Stimmen-ID mit der Eingabetaste. Verwende unter **Erweitert > Transkriptionsmodell** bei Azure den [Namen deines Transkriptions-Deployments](https://learn.microsoft.com/en-us/azure/foundry/openai/realtime-audio-reference), nicht den des Realtime-Deployments. Bei OpenAI ist es eine Modell-ID wie `gpt-4o-mini-transcribe`.
5. Wähle das Modell unter **Standardmodelle > Echtzeit-Sprachmodus**. Die Headset-Taste im Chat startet das Gespräch direkt mit diesem Modell und dessen Stimme. Ist kein Standard gesetzt, verwendet MatoLoop das erste verfügbare Realtime-Modell.

Das Realtime-Modell wertet deine Äußerung direkt als Audio aus. Der Dienst muss einzelne Audiobeiträge per `item_reference` verarbeiten und getrennte, eindeutig zugeordnete Funktionsantworten liefern können.

Das Modell schlägt nur vor, ob MatoLoop antworten, einen Beitrag ignorieren oder deinen Auftrag weitergeben soll. Für Aufträge verwendet MatoLoop das endgültige Transkript, keinen vom Modell formulierten Auftrag. Das Realtime-Modell kann weder Tools ausführen noch Freigaben erteilen. Wenn die native Auswertung ausfällt oder zu lange dauert, startet MatoLoop aus dem ungeklärten Beitrag keinen Auftrag. Starte das Gespräch dann neu.

Bei fehlender nativer Audioauswertung wechselt MatoLoop nicht automatisch auf dein Arbeitsmodell. Unerwartete autonome Antworten können das Gespräch beenden.

Das Mikrofon-Audio geht direkt an den Realtime-Dienst und kann nicht textlich pseudonymisiert werden. Der Dienst erhält außerdem den vorzulesenden Text und bei direkter Audioauswertung begrenzten Gesprächs- und Sessionkontext. Für Transkription, Modellaufrufe und Wiedergabe können Kosten anfallen. MatoLoop speichert keine Audioaufnahme. Für die Aufbewahrung beim Provider gelten dessen Einstellungen.

### Internen Sprachstack einrichten

1. Konfiguriere und aktiviere die drei Modelle bei ihren jeweiligen Providern: **Transkription** über Lemonade oder Azure Speech, ein **Chatmodell mit Streaming und Tool-Unterstützung** und **Sprachausgabe** über Azure Speech oder einen OpenAI-kompatiblen Dienst, der `/audio/speech` mit rohem 24-kHz-Mono-PCM unterstützt. Setze beim OpenAI-kompatiblen Modell die Fähigkeit **Sprachausgabe**, falls sie nicht erkannt wurde.
2. Wähle **Provider hinzufügen > Interner Sprachstack**. Vergib einen Namen und lege die Datenschutzvorgaben fest. Du brauchst keine eigene Adresse oder Zugangsdaten.
3. Wähle dort **Modell hinzufügen**, vergib einen Namen und wähle die drei vorhandenen Modelle.
4. Unterstützt das Chatmodell eine **Reasoning-Stufe**, kannst du sie für den Sprachstack festlegen. Probiere **Aus**, falls verfügbar, für schnellere Antworten. **Modellstandard** verwendet die Vorgabe des Chatmodells. Textchat und Subagenten behalten ihre eigenen Einstellungen.
5. Wähle unter **Stimme** eine gemeldete Stimme aus. Meldet der Dienst keine Stimmen, trage die genaue Stimmkennung ein. Du kannst mehrere solcher Sprachmodelle unter demselben Provider anlegen.
6. Wähle das gewünschte Modell unter **Standardmodelle > Echtzeit-Sprachmodus** und starte den [Sprachmodus](anhaenge-und-medien.md#echtzeit-sprachgesprache) über das Headset.

Wie bei Sprachnachrichten verwendet die Transkription deine **Bevorzugte Sprache** unter **Einstellungen > Allgemein > Grundeinstellungen**, sofern du eine festgelegt hast. Wenn die Sprachausgabe selbst als Eingabe erkannt wird, probiere Kopfhörer aus.

„Intern“ bedeutet, dass MatoLoop die Komponenten verbindet, nicht dass alle Dienste lokal laufen. Unterstützen Chatmodell und Provider Audioeingabe zusammen mit Tools, kann das Chatmodell den Mikrofonbeitrag direkt als WAV erhalten. Audio lässt sich nicht textlich pseudonymisieren. Wähle ein Chatmodell ohne Audioeingabe, wenn nur die gewählte Transkription dein Mikrofon-Audio erhalten soll.

Für Smalltalk genügt eine verwertbare Antwort mit Transkript. MatoLoop startet die separate Transkription nicht gleichzeitig. Für Aufträge und Sprachsteuerung, bei fehlender Unterstützung oder unklarer Erkennung verwendet MatoLoop die gewählte Transkription. Dabei kann derselbe Beitrag nacheinander an beide Dienste gehen.

Das Chatmodell des Stacks steuert das Gespräch und kann Antworten für die Wiedergabe zusammenfassen. Es ersetzt nicht das Arbeitsmodell der Session und hat keinen eigenen Datei- oder Terminalzugriff. Das Sprachausgabemodell erhält den vorzulesenden Text. **Auch ein öffentliches Ziel kann für seine Aufgabe private Inhalte erhalten**, etwa Profilangaben als Schreibhinweis, Auszüge der aktiven Session oder eine Freigabefrage. Wähle nur Dienste aus, denen du diese Daten anvertrauen möchtest.

Ist ein bestehender Sprachstack wegen fehlender Tool-Unterstützung nicht verfügbar, bearbeite ihn unter **Provider** und wähle ein geeignetes **Chatmodell**. Transkription und Sprachausgabe müssen keine Tools unterstützen.

Synchronisiere den OpenAI-kompatiblen Provider nach Änderungen erneut. MatoLoop erkennt `speech_generation`, `text_to_speech` und `tts`. Ohne explizite Fähigkeiten berücksichtigt es reine Text-zu-Audio-Modelle und gemeldete Stimmen (`speech_voices`). Mit `default_speech_voice` kann der Dienst eine Stimme vorauswählen.

### Kimi Code (Abonnement)

Wähle **Kimi Code (Abonnement)** und trage einen API-Key aus der [Kimi-Code-Konsole](https://www.kimi.com/code/console) ein. Die Vorlage setzt `https://api.kimi.ai/coding/v1` und **Responses API** voraus; für China kann `https://api.kimi.com/coding/v1` verwendet werden. Gespeichert wird eine normale OpenAI-kompatible Verbindung mit verschlüsseltem Schlüssel. Moonshot-API-Keys und separat abgerechnetes API-Guthaben sind damit nicht austauschbar.

Synchronisiere und aktiviere die verfügbaren Modelle. Falls die Erkennung nicht angeboten wird, hinterlege die Modell-ID manuell, beispielsweise `kimi-for-coding` oder `k3.1-pro`. Prüfe das Kontextfenster gegen deinen Tarif; MatoLoop unterstellt keinen pauschalen 1-Mio.-Token-Zugang. Die unterstützten einstellbaren Modelle bieten **Low**, **High** und **Max** an. Thinking bleibt aktiviert, damit Kimi Anfragen nicht ablehnt oder auf ein anderes Modell umleitet; `kimi-for-coding-highspeed` bietet keine einstellbaren Reasoning-Stufen.

Das Abo ist laut [Kimi-Nutzungsrichtlinien](https://www.kimi.com/code/docs/en/kimi-code/community-guidelines.html) für persönliche interaktive Nutzung vorgesehen, nicht für unbeaufsichtigte Automatisierung, Batch-Jobs oder geteilten API-Zugang. Verwende es daher nicht für Hintergrundfunktionen wie Dreaming oder geplante Aufgaben. Kontingente und Ratenlimits gelten auch in MatoLoop; eine Freigabe für deinen Client und Tarif muss bei Kimi bestehen. MatoLoop verwendet seine echte Clientkennung, keine nachgeahmte Kimi-CLI-Identität.

### OpenAI-kompatible Bildserver

Verwende die `/v1`-Basis-URL des Bildservers beim allgemeinen OpenAI-kompatiblen Provider. Aktiviere am Modell nur die tatsächlich unterstützten Fähigkeiten **Bildgenerierung** und **Bildbearbeitung** und wähle es unter **Standardmodelle > Bilder**. Die Fähigkeiten werden nicht zwingend automatisch erkannt und können manuell gesetzt werden.

Wenn der Bildserver `response_format` ablehnt, aber standardmäßig Base64-Bilddaten (`b64_json`) zurückgibt, deaktiviere beim Provider **Bei der Bildgenerierung response_format mitsenden**. Für MAI Image in Microsoft Foundry verwende einen separaten Provider mit der Basis-URL `https://<ressource>.openai.azure.com/mai/v1`. Die Einstellung ist standardmäßig aktiviert und gilt nicht für die Bildbearbeitung.

MatoLoop verwendet `/images/generations` (JSON) und `/images/edits` (Multipart mit geordneten `image[]`-Dateien) und erwartet Base64-Bilddaten in `data[].b64_json`. Reine URL-Antworten werden nicht unterstützt. Eine Chat-Anbindung allein genügt nicht.

Bei Qwen-Image-Turbo über Gufo lässt du die Schrittzahl weg oder verwendest acht Schritte. Sende keine vom Server nicht unterstützten Zusatzparameter. Modellladen und gegenseitiges Entladen verwaltet der Modellserver beziehungsweise ein vorgeschalteter Dienst wie llama-swap, nicht MatoLoop. Die Standardwartezeit beträgt 300 Sekunden und muss auch einen möglichen Modellwechsel abdecken. Prüfe Modelllizenz und Vertrauenslevel; Quellbilder werden nicht textlich pseudonymisiert.

### Lemonade

MatoLoop erkennt installierte Chat-, [Entscheidungs-](#entscheidungsmodell-einrichten) und Medienmodelle eines Lemonade-Servers. Synchronisiere die Modellliste, um die Fähigkeiten und gemeldeten Ausgabelimits zu aktualisieren. Das Label `chat` kennzeichnet Chatmodelle auch bei neuen Backends wie Loom. Ohne dieses Label erkennt MatoLoop weiterhin bekannte Chat-Backends. Entscheidungsmodelle bleiben davon ausgenommen. Laden, Entladen und Speicherbelegung verwaltest du in Lemonade.

Für `NemoChonk-Nano-95B-A7B-Preview-Loom` kannst du auch dann zwischen **Niedrig**, **Hoch** und **Maximum** wählen, wenn Lemonade keine Reasoning-Stufen meldet. Der Modellstandard ist **Hoch**.

Synchronisiere den Provider, damit Modelle mit dem Lemonade-Label `edit` die Fähigkeit **Bildbearbeitung** erhalten. Wähle ein solches Modell unter **Standardmodelle > Bilder** oder als **Abweichendes Modell für Bildbearbeitung**. Für einen Chat-Aufruf muss das Agentenprofil **Bilder bearbeiten** erlauben. Quellbilder werden an Lemonade übertragen und nicht textlich pseudonymisiert.

### Azure Speech

Verwende einen HTTPS-Ressourcenendpunkt wie `https://my-speech.cognitiveservices.azure.com` oder einen regionalen Endpunkt wie `https://westeurope.api.cognitive.microsoft.com` und den API-Schlüssel. Synchronisiere die Modelle; dabei prüft MatoLoop die verfügbaren Transkriptionssprachen und Stimmen. Dienstregion, Tarif, Quoten und Sprachen müssen bei Azure passend verfügbar sein.

- Aktiviere `azure-speech-fast-transcription` und wähle es unter **Standardmodelle > Transkription**, um aufgezeichnetes Audio zu transkribieren. Das Originalaudio wird übertragen und kann nicht textlich pseudonymisiert werden.
- Aktiviere `azure-speech-tts` und wähle es unter **Standardmodelle > Spracherzeugung**, um Text als WAV-Datei ausgeben zu lassen. Erlaube im Agentenprofil **Sprache erzeugen** und bitte den Agenten beispielsweise: „Erzeuge eine Sprachausgabe dieses Textes: …“. Der bestehende Schutz für Kennungen und Secrets wird vor der Textübertragung angewendet, sofern er für das Modell aktiviert ist.

Unter **Standardmodelle** erscheint beim Azure-Modell direkt unter **Spracherzeugung** die **Standardstimme**. Durchsuche die verfügbaren Stimmen beispielsweise nach `de-DE`, wähle eine Stimme und klicke auf **Speichern**. Fehlen die Stimmen, synchronisiere den Azure-Speech-Provider erneut. Die Vorgabe gilt für dieses Modell; ein Wechsel des Modells übernimmt keine fremde Stimme. Persönliche Stimmenvorgaben überschreiben die globale Auswahl. **Automatische Auswahl** setzt deine Abweichung zurück und übernimmt die geerbte Stimme beziehungsweise den Providerstandard `en-US-AvaMultilingualNeural`.

Eine ausdrücklich im Chat gewünschte Stimme hat Vorrang, beispielsweise `de-DE-KatjaNeural`. Du kannst dort auch die Geschwindigkeit zwischen `0.5` und `2.0` wählen; DragonHD- und Dragon HD Omni-Stimmen unterstützen nur die Standardgeschwindigkeit `1.0`. Verschwindet eine gespeicherte Stimme aus dem Katalog, entfernt die nächste Synchronisierung ihre Vorgabe und stellt die Vererbung wieder her. MatoLoop akzeptiert höchstens 64 KiB einschließlich des erzeugten SSML-Markups pro Aufruf. Azure gibt höchstens zehn Minuten Audio pro Anfrage zurück; teile längere Texte vorher auf. Es gibt keine automatische Aufteilung oder automatische Vorlesefunktion für Chatantworten. Azure Speech bietet hier weder Chat noch Live-Transkription.

## Modelle synchronisieren

Neu erkannte Modelle beginnen normalerweise deaktiviert; bestimmte hostseitig ergänzte native Medienmodelle können aktiv sein. Aktiviere und teste benötigte Modelle. Die Synchronisierung erhält interne IDs und eigene Laufzeiteinstellungen für weiterhin gemeldete Modelle. Meldet der Provider ein zuvor automatisch erkanntes Modell nach erfolgreicher Synchronisierung nicht mehr, wird es entfernt. Manuell angelegte Einträge bleiben erhalten. Ein Synchronisierungsfehler ändert den letzten gültigen Katalog nicht.

Bei OpenAI-kompatiblen Providern erkennt MatoLoop explizite Fähigkeitslisten und Fähigkeitsobjekte. `chat_completion` und `function_calling` werden als **Chat** und `image_to_image` als **Bildbearbeitung** übernommen; `vision` allein bedeutet nicht Bildbearbeitung. Unbekannte Fähigkeiten werden ignoriert. Fehlende oder unvollständige Angaben kannst du am Modell unter **Modellfähigkeiten** korrigieren, auch bei automatisch entdeckten Modellen. Verbindliche Providerangaben, etwa von Azure Speech oder Lemonade, bleiben schreibgeschützt. Automatisch übernommene Fähigkeiten folgen späteren Providerangaben, solange du sie nicht geändert hast. Eigene Änderungen bleiben bei der Synchronisierung erhalten. Ältere Modelle ohne gespeicherten Vergleichswert behalten ihre vorhandenen Fähigkeiten; ergänze fehlende Fähigkeiten dort bei Bedarf einmal selbst. Erkannte Fähigkeiten ersetzen keine Tool-Berechtigungen und erteilen keine Aktionsrechte.

Wird ein Modell gelöscht, deaktiviert oder bei der Synchronisierung entfernt, verschwindet es aus der Modellauswahl. Betroffene Zuordnungen fallen auf die jeweils geerbte Vorgabe zurück. Für private Verläufe wird dabei kein öffentliches Chatmodell automatisch ausgewählt. Bei Subagenten gilt das [gewählte Hauptmodell als freigegebener Ersatz](freigaben-und-datenfreigabe.md#was-du-mit-der-modellwahl-freigibst). Deaktivierte Modelle bleiben in der Provider-Verwaltung sichtbar, damit du sie wieder aktivieren kannst. Alte Zuordnungen werden dabei nicht wiederhergestellt.

## Laufzeiteinstellungen

Bei direkten Modellen konfigurierst du Kontextfenster, Auto-/manuelles Ausgabelimit, Streaming, Tool-, Paralleltool- und Bildunterstützung, Memory, Vertrauenslevel und Reasoning je Modell. **Auto** lässt ein unbekanntes Ausgabelimit beim Provider; MatoLoop prüft trotzdem seinen lokalen Kontextbudget-Schätzwert. Ein manuelles Limit ist eine Obergrenze, keine reservierte feste Ausgabe.

Bei virtuellen Providern gelten die Datenschutzvorgaben für alle zugehörigen Modelle. Eine Memory-Sperre des Providers oder des ausführenden Chatmodells bleibt wirksam. Ist die Pseudonymisierung am virtuellen Provider oder am jeweiligen Ziel aktiv, schützt MatoLoop den Text für dieses Ziel. Das Mikrofon-Audio wird nicht pseudonymisiert.

Bei OpenAI-kompatiblen Chatmodellen und Lemonade haben gültige **Reasoning-Stufen** aus der Modellsynchronisierung Vorrang. Synchronisiere bereits eingerichtete DeepSeek-Modelle erneut, damit MatoLoop die gemeldeten Stufen und den Standard übernimmt. Meldet der Provider nur, dass das Modell nachdenken kann, kennt MatoLoop damit noch keine Stufen.

Öffne **Erweiterte Laufzeit → Reasoning-Stufen (Ersatzwerte)** und wähle die vom Modell unterstützten Stufen aus. Für NemoChonk Nano kannst du beispielsweise **Niedrig**, **Hoch** und **Maximum** hinterlegen und **Hoch** als Standard auswählen. **Providerstandard** lässt die Stufe bei einer Anfrage ohne eigene Auswahl offen.

Sobald der Provider Stufen meldet, bleiben die Ersatzwerte gespeichert, aber inaktiv. Entfallen die gemeldeten Stufen wieder, greifen zuerst deine Ersatzwerte, dann das integrierte Modellprofil. Entferne alle Ersatzwerte, um wieder nur die automatische Erkennung und das Modellprofil zu nutzen.

Unter **Kontextlimit** übernimmt **Standard** den vom Provider gemeldeten Standardwert und **Maximal** das gemeldete Maximum. Sind beide gleich, erscheint dafür nur **Standard**.

Du kannst auch eine feste Größe von **4K** bis **1M (1.000.000)** wählen, zum Beispiel **512K (524.288)**. MatoLoop blendet doppelte Werte und Größen über dem gemeldeten Maximum aus. Meldet der Provider kein Maximum, prüfe selbst, ob das Modell die gewählte Größe unterstützt.

Mit **Eigener Wert** kannst du das Fenster frei einstellen, ohne ein bekanntes Maximum zu überschreiten. Meldet der Provider keinen Wert, ist bei neu erkannten Modellen **128.000 Tokens** der Startwert. Ein separates Eingabelimit des Providers gilt weiterhin.

Meldet ein OpenAI-kompatibler Provider wie DeepSeek das Kontextfenster über `context_window`, erkennt MatoLoop es bei der Synchronisierung als Maximum. Steht dein Modell danach noch auf **Eigener Wert** mit **128.000 Tokens**, wähle unter **Kontextlimit** die Option **Maximal** und speichere, wenn du das volle Fenster nutzen möchtest.

**Vor einem Modell- oder Profilwechsel:** Das gewählte Chatmodell kann auch private Inhalte aus dem bisherigen Verlauf dieser Session erhalten. Prüfe deshalb, [was du mit der Modellwahl freigibst](freigaben-und-datenfreigabe.md#was-du-mit-der-modellwahl-freigibst). Bleibt die Auswahl bei einem privaten Verlauf leer, wähle das Chatmodell selbst. Bei aktiver Sperre für öffentliche Chatmodelle muss es ein privates Modell sein.

Unter **Administration > Provider > Einstellungen > Modelltrennung** legst du die Vertrauenslevel fest. Unter **Administration > Allgemein > Grundeinstellungen** findest du die öffentliche Adresse und einen direkten Link zur Modelltrennung. **Kennungen und Secrets pseudonymisieren** bleibt unabhängig einstellbar. Modelle können den Providerwert übernehmen oder überschreiben.

## Standardmodelle und Sessionvorlagen

Gemeinsame Zuordnungen stehen unter **Administration > Standardmodelle**. Mit dem Gruppenrecht **Standardmodelle festlegen** wählst du unter **Einstellungen > Modelle & Nutzung > Standardmodelle** persönliche Vorgaben für folgende Zwecke:

- Agent und Reasoning-Vorgabe.
- Subagenten.
- Kontextkomprimierung und Titelgenerierung.
- Memory / Dreaming mit eigener Reasoning-Vorgabe.
- Bild-, Video- und Audioanalyse.
- Bild-, Sprach- und Audiogenerierung sowie Transkription.

Unter **Subagenten** bestimmst du, wie MatoLoop das Modell für Teilaufträge auswählt:

- **Sessionmodell übernehmen** (Standard): Bei **MatoLoop Adaptive** bewertet dasselbe Adaptive-Profil jeden neuen Teilauftrag separat. Bei einem festen Modell übernimmt der Subagent das Modell und die Reasoning-Stufe des Hauptagenten.
- **Aktives Modell übernehmen**: Der Subagent verwendet das tatsächlich arbeitende Modell samt Reasoning. Auch bei Adaptive erfolgt keine neue Einstufung.
- **Eigenes Modell**: Wähle direkt ein Chatmodell mit Tool-Unterstützung oder ein eigenes Adaptive-Profil aus der Liste.

Deine persönliche Auswahl ersetzt die globale Vorgabe. Mit **Globale Einstellung übernehmen** setzt du sie zurück.

Adaptive bewertet die Anweisung und den eigenen Subagentenverlauf, nicht den Hauptchat. Korrekturen im laufenden Auftrag behalten das separat gewählte Modell bei. **Bei einem Folgeauftrag kann ein anderes Modell den bisherigen Subagentenverlauf erhalten.**

Ohne eigenes Modell für die Kontextkomprimierung fasst das Chatmodell den Verlauf zusammen. Wählst du dafür ein öffentliches Hilfsmodell, kann es auch privaten Verlauf erhalten.

Das Dropdown **Agentenprofil** zeigt unter **Standard** alle Modellvorgaben. Wähle ein Profil, um nur dessen **Agentmodell** und **Reasoning-Stufe** anzupassen. Außer bei **Subagenten** setzt **Automatische Auswahl** den eigenen Wert auf die geerbte Vorgabe zurück. Der Hinweis **Effektiv** zeigt die bekannte Vorgabe; **Auswahl zur Laufzeit** bedeutet, dass der bestehende Fallback erst bei der Verwendung entscheidet. Änderungen werden mit **Speichern** übernommen. Hilfs- und Medienmodelle bleiben von Profilvorgaben unberührt. Die weiteren Einstellungen eines Agentenprofils verlinken direkt auf dessen Modellauswahl.

Die **Reasoning-Stufe** neben **Memory / Dreaming** gilt für Memory-Extraktion, den Abgleich mit vorhandenen Erinnerungen und Session-Zusammenfassungen. Du kannst nur unterstützte Stufen auswählen; ein Modellwechsel setzt eine unpassende eigene Stufe zurück. Ohne unterstützte geerbte Vorgabe verwendet **Automatische Auswahl** wie beim Agentmodell den Modell-/Providerstandard, nicht eine fest vorgegebene Stufe. Höhere Stufen können Laufzeit und Tokenverbrauch erhöhen; bessere Ergebnisse sind nicht garantiert.

**Bilder** legt das gemeinsame Standardmodell für Bilderzeugung und Bildbearbeitung fest. Unter **Abweichendes Modell für Bildbearbeitung** kannst du ein ausführbares, bildbearbeitungsfähiges Modell wählen. **Automatische Auswahl** übernimmt zunächst eine globale Bearbeitungsvorgabe; ohne diese verwendet die Bildbearbeitung das gemeinsame Bildmodell, sofern es Bildbearbeitung unterstützt. Eine persönliche Vorgabe für **Bilder** ersetzt keine geerbte globale Bearbeitungsvorgabe. Die bestehenden aktiven Modell-Fallbacks bleiben erhalten.

Mit dem Gruppenrecht **Eigene Sessionvorlagen** bearbeitest du deine Vorlagen unter **Einstellungen > Agenten > Sessionvorlagen**. Ohne dieses Recht kannst du weiterhin verfügbare gemeinsame Vorlagen nutzen. Administratoren verwalten sie unter **Administration > Sessionvorlagen**.

Lege verfügbare Agenten, Startagent, Memory und optional Chatmodell und Reasoning-Stufe fest. **Allgemein** bietet Allgemein/Sysadmin und volles Memory. **Coding** bietet Plan/Build/Interactive und startet mit Plan. Der mitgelieferte Memory-Modus ist [**Lesen auf Abruf**](memory-und-dreaming.md#session-modi). Gespeicherte Einstellungen bleiben erhalten; Änderungen an einer Vorlage gelten nur für neue Sessions.

**Agenten für den Tastaturwechsel** legt fest, zwischen welchen Profilen du im Eingabefeld mit **Strg/⌘ + .** wechselst. In **Coding** sind das standardmäßig Plan und Build, sonst alle verfügbaren Agenten. Ist ein Profil außerhalb der Auswahl aktiv, ändert der Shortcut nichts. Alle verfügbaren Profile bleiben im Menü auswählbar.

Auf dem iPad kannst du **⌘** gedrückt halten und mit jedem Druck auf **.** zum nächsten Profil wechseln. Falls das nicht klappt, nutze **Strg + .**. Ist die Befehlsliste im Eingabefeld geöffnet, hat das Schließen der Liste per Escape Vorrang.

Ein agentenspezifischer Sessionwert gewinnt vor dem sessionweiten Wert, dann folgen persönliche und globale Profilvorgaben und schließlich persönliche und globale Standardwerte. Modell und Reasoning werden unabhängig vererbt. Hilfs- und Medienmodelle verwenden ihre eigenen Vorgaben.

Du kannst das Agentenprofil auch dann wechseln, wenn sein bisheriges Modell nicht mehr verfügbar ist. Zeigt der Chat **Modell wählen**, wähle vor dem Senden ein Modell mit Tool-Unterstützung. Plan, Build und Interactive verlangen außerdem einen verbundenen Computer mit zugänglichem Arbeitsordner.
