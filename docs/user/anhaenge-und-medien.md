# Anhänge, Diktat und Medien

## Nachrichtenanhänge

Du kannst Dateien über Dateiauswahl oder Zwischenablage anhängen oder direkt auf die Nachrichteneingabe ziehen. Beim Ziehen von Dateien zeigt die Eingabe **Dateien hier ablegen** an; nach dem Ablegen erscheinen sie als Anhänge im Entwurf und werden erst beim Senden hochgeladen. Anzahl, Einzelgröße und Gesamtgröße legen Administratoren unter **Administration > Nutzung & Limits > Instanzlimits** fest. Browserlokale Anhangsentwürfe bleiben über alle Sessions zusammen auf 256 MiB begrenzt.

Uploads und Dokumentableitungen gehören zur jeweiligen Session. Das Original bleibt zum Download verfügbar. Der Agent kann Dokumenttext ab der zuletzt angezeigten Zeile weiterlesen, ohne dafür PDF-Seiten als Bilder zu laden. Bereits an das Modell gesendete Textauszüge bleiben Teil des Chatkontexts, auch wenn du die Quelldatei änderst oder löschst.

Unterstützen Chatmodell und Provider das Format, erhält das Modell Bilder, Audio, Video, PDF oder Office-Dokumente direkt im Gespräch. So kannst du zum Beispiel nach einem bestimmten Akkord fragen, ohne den Titel erneut anzuhängen. Auch ein später gewähltes kompatibles Modell kann die Medien erhalten. Sprachnachrichten gehen standardmäßig als Transkript in den Chat. **Binärdaten werden nicht pseudonymisiert.** Wenn du nur einen Ausschnitt eines vertraulichen Dokuments teilen möchtest, sende nur diesen Ausschnitt.

Wie viele Medien das Chatmodell über mehrere Nachrichten hinweg sehen kann, hängt von seiner Kontextgröße ab. Meldet der Anbieter ein kleineres Eingabelimit, zählt dieses. Das Limit für Anhänge pro Nachricht bleibt davon unabhängig.

| Kontextgröße in Tokens | Medien im Chatkontext |
| --- | ---: |
| bis 32.000 | 8 |
| 32.001 bis 128.000 | 16 |
| 128.001 bis 256.000 | 32 |
| ab 256.001 | 64 |

Alle Medien zusammen dürfen höchstens 50 MiB belegen. Bis zu vier davon können andere Dateien als Bilder sein. Bilder und Dokumente teilen sich 40 MiB und 100 Seiten oder Bilder. Pro Bild oder Dokument zählen höchstens 20 MiB Originalgröße für die direkte Übergabe. Anbieter können engere Grenzen setzen.

Überschreiten neue Medien ein Limit, fällt zunächst die ältere Hälfte aus dem Modellkontext, bei Bedarf mehr. Passt ein hochgeladenes Dokument nicht vollständig in den Kontext, erhält das Modell nach Möglichkeit einen Textauszug. Die Originaldateien bleiben erhalten. Der Agent kann sie erneut lesen; der Dateiname allein lädt sie nicht nach.

## Bildverarbeitung

Liest ein reines Textmodell eine Bilddatei, kann das konfigurierte Vision-Modell das Bild anhand deiner aktuellen Frage beschreiben. Das gilt auch für ein öffentliches Vision-Modell in einem privaten Chat. Unter **Lese Datei** siehst du, welches Modell die Bildbeschreibung erstellt hat.

Browser-Screenshots und die für ein bildfähiges Chatmodell gelesenen Bilder und PDF-Seiten bleiben als interne Anhänge in der jeweiligen Session. Sie erscheinen nicht als eigene Download-Ergebnisse. Du kannst im Chat nachfragen, ohne die Aufnahme zu wiederholen. Auch ein später gewähltes bildfähiges Modell kann diese Bilder erhalten.

Ohne direkte PDF-Unterstützung zeigt die Vorschau bis zu vier Seiten vollständig, bei längeren Dokumenten zunächst die erste Seite. Scheitert das Speichern, erhält das Modell den verfügbaren Text und einen Hinweis, aber kein Seitenbild. Bitte den Agenten dann bei Bedarf, die betreffende Seite erneut zu lesen. Für ein reines Textmodell kann das konfigurierte Vision-Modell die Seiten auswerten. Das gilt auch für ein öffentliches Vision-Modell in einem privaten Chat.

PDFs öffnen sich in der Dateivorschau. Mit **PDF separat öffnen** zeigst du das Dokument in einem eigenen Fenster oder Tab an. Die Desktop-App hat für beide Ansichten einen integrierten PDF-Viewer. Dort kannst du die Seitenzahl eingeben, zoomen und Text suchen. Im Browser hängt die eingebettete Vorschau von dessen PDF-Unterstützung ab.

Bei einer Bildbearbeitung speichert MatoLoop sowohl die unmittelbaren Quellen als auch eine kontrollierte Ursprungslinie. Wenn du eine Bearbeitung derselben Bildlinie für die Session freigibst, können daraus erzeugte Bilder erneut bearbeitet werden, ohne bei jedem Zwischenergebnis nachzufragen. Andere Bilder, Sessions, Modelle oder Vertrauenslevel bleiben von dieser Freigabe getrennt.

Externe Markdown-Bilder werden nicht automatisch geladen. Du entscheidest je Ursprung und Session, ob der Browser die externe Ressource abrufen darf.

## QR-Codes

Der Agent kann QR-Codes lokal und ohne Bildgenerator als scannbare PNG-Datei erzeugen. Zum Lesen hänge ein Bild mit einem QR-Code an und formuliere einen kurzen Auftrag. Die Verarbeitung findet lokal statt; QR-Bilder und codierte Inhalte werden dafür nicht an einen Medienprovider gesendet.

## Sprachnachrichten

Tippe auf die Mikrofontaste und erlaube dem Browser oder der App den Mikrofonzugriff. Beim Stoppen hängt MatoLoop die Aufnahme an deinen Entwurf. Sie endet spätestens nach fünf Minuten. Du kannst sie anhören, entfernen oder weitere Aufnahmen hinzufügen. Scheitert das Anhängen an den Grenzen, kannst du **Anhängen**, **Herunterladen** oder **Verwerfen** wählen.

Auf dem iPhone und iPad nimmt die App direkt über iOS auf. Andere Audiowiedergaben können dabei pausieren. Bei einer Unterbrechung kann die App den aufgenommenen Teil für deinen Entwurf sichern. Entsperre dazu das Gerät und öffne die App wieder. Prüfe den Entwurf vor dem Senden. Im Browser und in der PWA bestimmt der Browser das Audioverhalten.

Während der Aufnahme hält MatoLoop den Bildschirm nach Möglichkeit eingeschaltet und gibt ihn beim Stoppen oder Abbrechen wieder frei. Unterstützt der Browser dies nicht oder lehnt das Gerät es ab, bleibt die Aufnahme nutzbar. Manuelles Sperren oder ein Appwechsel kann die Aufnahme weiterhin unterbrechen; das Wachhalten ermöglicht keine garantierte Hintergrundaufnahme.

Beim Senden wird das Original gespeichert und bei verfügbarer Transkription der erkannte Text ergänzt. Das Transkriptionsmodell wählst du unter **Einstellungen > Modelle & Nutzung > Standardmodelle > Transkription**, nicht am Agentenprofil. Diese ausdrückliche Benutzeraktion erzeugt keine weitere Tool-Freigabe; technisch deaktivierte Transkription bleibt deaktiviert. Aufnahme und Versand funktionieren auch ohne Transkription, und Fehler lassen das Original erhalten. [Azure Speech](provider-und-modelle.md#azure-speech) ist eine mögliche Transkriptionsquelle; dabei wird das Originalaudio an Azure übertragen.

Gesendete Aufnahmen besitzen einen Audioplayer und einen Download der Originaldatei. Nur das Originalaudio wird dauerhaft gespeichert. Für Transkription und Wiedergabe erzeugt MatoLoop bei Bedarf vorübergehend eine WAV-Datei aus dem geprüften Original, ohne der Session eine doppelte Datei hinzuzufügen. Ältere WAV-Begleitdateien bleiben wegen bestehender Dateiverweise gespeichert, werden für Wiedergabe und Transkription aber nicht mehr benötigt. Das Modell kann später erneut auf den Anhang zugreifen, auch für eine weitere Transkription. Wenn du eine Nachricht wieder in den Entwurf übernimmst, bleibt das Audio erhalten; ein bereits enthaltenes erfolgreiches Transkript wird beim erneuten Senden nicht nochmals angehängt.

Verhindert eine Anhangsgrenze das Hinzufügen, bleibt die Aufnahme für einen weiteren Versuch, einen Download oder das ausdrückliche Verwerfen verfügbar. Beim Wechsel der Session bleiben fertige Aufnahmen im ursprünglichen Entwurf erhalten. Ungesendete Aufnahmen sind Entwürfe im Browserspeicher und keine serverseitigen Sessiondateien; eingereihte Nachrichten verwenden den dauerhaften Browser-Postausgang.

## Audio und Video analysieren

Hänge die Datei an oder nenne ihren Pfad auf dem ausgewählten Computer. Frag zum Beispiel: „Wann setzt die Musik ein?“ Audiodateien bis 120 Sekunden und 25 MiB können direkt in den Chat gelangen. Längere Aufnahmen kann der Agent abschnittsweise analysieren. Unter **Lese Datei** erkennst du an **Direkt im Chatkontext**, dass die Datei für das Chatmodell bestimmt ist. Bei einer **separaten Audioanalyse** erhält der Chat dagegen eine Beschreibung.

Die Leserechte deines Profils gelten für alle Dateiformate, auch in **Plan** und **Build**. Kann das aktive Modell die Aufnahme nicht selbst auswerten, nutzt MatoLoop das passende Hilfsmodell aus **Standardmodelle**. Es erhält die Aufnahme oder Ausschnitte davon und deine aktuelle Frage. Mit der [Modellwahl](freigaben-und-datenfreigabe.md#was-du-mit-der-modellwahl-freigibst) gibst du diese Verarbeitung auch für ein öffentliches Hilfsmodell frei.

Für eine Abschrift frag zum Beispiel: „Transkribiere diese Aufnahme wortgetreu.“ Steht für Audio nur ein Transkriptionsmodell zur Verfügung, erhält der Chat ein Transkript. Daraus lassen sich Musik und Hintergrundgeräusche nicht verlässlich bestimmen.

Bei Videos ohne passende native Videounterstützung nutzt MatoLoop ausgewählte Einzelbilder. Standardmäßig erhältst du eine Übersicht. Frag zum Beispiel nach einer Schritt-für-Schritt-Anleitung oder nach Zeitstempeln, wenn du eine dichtere Bildauswahl brauchst.

Kann das Videomodell die Tonspur nicht selbst auswerten, brauchst du zusätzlich ein Modell unter **Einstellungen > Modelle & Nutzung > Standardmodelle > Transkription**. Die Berechtigung **Transkriptionsdienst beim Lesen nutzen** gilt nur für den separaten Dienst, nicht für Modelle mit eigener Audioverarbeitung. Der globale Schalter **Transkriptionsdienst aktivieren** unter **Tools > Tool-Einstellungen > Globaler Standard** betrifft auch Sprachnachrichten und Diktat.

## Echtzeit-Sprachgespräche

Richte [GPT-Realtime über OpenAI API](provider-und-modelle.md#openai-api), einen [Realtime-Provider](provider-und-modelle.md#azure-openai-realtime-und-openai-realtime) oder einen [internen Sprachstack](provider-und-modelle.md#internen-sprachstack-einrichten) ein. Dein Browser benötigt Mikrofonzugriff über HTTPS oder `localhost`. Externe Realtime-Dienste nutzen WebRTC, der interne Stack nutzt Web Audio.

Dein Mikrofon-Audio geht an den Realtime-Dienst oder über MatoLoop an die Transkription und gegebenenfalls das audiofähige Gesprächsmodell. Es lässt sich nicht textlich pseudonymisieren. **Mit der Modellauswahl gibst du die für das Gespräch nötigen Daten auch für öffentliche Sprachdienste frei.** Dazu können private Profilangaben, Sessioninhalte und Freigabefragen gehören. Die Rechte des arbeitenden Agenten ändern sich nicht. Im Chat bleiben Arbeitsaufträge und Antworten erhalten, aber keine Audioaufnahme. Für die Aufbewahrung beim Provider gelten dessen Einstellungen. Transkription, Gesprächssteuerung, Agentenarbeit und Vorlesen können Kosten verursachen.

1. Öffne eine normale Session und wähle die Headset-Taste **Sprachmodus starten**. Ohne ausgewählte Session startest du im persönlichen Chat. Auch dort muss der Entwurf leer sein, ohne Anhänge oder vorgemerkte Nachrichten. Du kannst einem laufenden Textauftrag beitreten, ohne ihn neu zu starten. Das Modell unter **Einstellungen > Modelle & Nutzung > Standardmodelle > Echtzeit-Sprachmodus** muss verfügbar sein. Ohne Vorgabe verwendet MatoLoop das erste verfügbare Realtime-Modell.
2. Erteile gegebenenfalls die Browserberechtigung für das Mikrofon. Das Mikrofon bleibt bis zum vollständigen Verbindungsaufbau ausgeschaltet.
3. Die Sprachansicht ersetzt den Verlauf in derselben Session. Sprich, sobald die Kugel türkis ist. Beim Nachdenken wird sie violett, beim Sprechen blau und bei stummem Mikrofon grau. Sehr kurze Zwischenphasen werden ausgeblendet. Die Kugel reagiert auf deine Stimme und beim internen Sprachstack auch auf die Lautstärke der Antwort. Bei reduzierter Bewegung bleibt sie ruhig. Du kannst die Antwort durch Sprechen unterbrechen oder **Sprache stoppen** wählen. Das stoppt die Sprachausgabe, nicht einen bereits angenommenen Auftrag.
4. Mit **Stummschalten** schaltest du nur dein Mikrofon aus; **Mikrofon an** aktiviert es wieder. Die Sprachausgabe läuft weiter. Mit **Zum Textchat** oder **Gespräch beenden** legst du auf und siehst wieder den normalen Chatverlauf derselben Session. Du kannst direkt weiterschreiben. Laufende Arbeiten gehen weiter.

Beim internen Sprachstack kannst du dich schon korrigieren, während das Gesprächsmodell nachdenkt. Dein Einwurf geht an das Gespräch, nicht automatisch an den laufenden Arbeitsauftrag. MatoLoop speichert den erkannten Text der aktuellen Gesprächsrunde vorübergehend in einer eigenen, nicht sichtbaren Datenbank-Session. Beim Auflegen wird sie gelöscht, nach einem Absturz beim nächsten Backend-Start. Arbeitsaufträge im Chat bleiben erhalten.

**Beim Wechsel des Browser-Tabs bleibt ein laufendes Gespräch aktiv.** Das Mikrofon hört weiter zu, sofern du es nicht stummschaltest. Warte vor dem Tabwechsel, bis die Verbindung steht. Ein noch laufender Start wird beim Ausblenden abgebrochen.

Im Vordergrund hält MatoLoop den Bildschirm nach Möglichkeit eingeschaltet. Browser und Betriebssystem können einen Tab im Hintergrund anhalten. In der [iPhone-App](anmeldung-und-oberflaeche.md) startet das Gespräch im Vordergrund. Warte auf **Ich höre zu**, bevor du das iPhone sperrst. Bei internem Sprachstack und WebRTC übernimmt die App die Audioverbindung unabhängig von der Webansicht. Nach einem Verbindungsabbruch musst du das Gespräch selbst neu starten.

Die iOS-App regelt die Lautstärke anderer Apps nicht selbst. iOS kann Musik während eines Anrufs oder einer Aufnahme pausieren. MatoLoop gibt danach die Audiositzung frei. Ob die Musik weiterläuft, entscheiden iOS und deine Wiedergabe-App.

In langen Gesprächen kann MatoLoop ältere Dialoge im Hintergrund zusammenfassen. Dazu erhält das konfigurierte Verdichtungsmodell Gesprächsanteile als Text. Ohne diese Auswahl kann der interne Sprachstack sein Gesprächsmodell verwenden, externe Echtzeitsprache aber nicht dein Arbeitsmodell. Die Verdichtung kann zusätzliche Modellkosten verursachen. Die Zusammenfassung gilt nur für die laufende Verbindung. Fehlen frühere Details, wiederhole sie vor einem Auftrag. Eine Zusammenfassung ist keine Freigabe.

Unter der Kugel wählst du wie im Textchat das Agentenprofil, das Arbeitsmodell und, falls das Modell es unterstützt, den Reasoning-Aufwand. Die Auswahl gilt für den nächsten Auftrag. Ein laufender Auftrag behält seine Einstellungen und das Gespräch bleibt verbunden. Das Arbeitsmodell kann vom Gesprächsmodell abweichen.

Frage zum Beispiel: „Welche Arbeitsmodelle gibt es?“ oder „Welche Profile stehen zur Auswahl?“ Hör dir die Liste mit bis zu zehn Einträgen vollständig an und sage dann „Nimm das zweite“. MatoLoop nennt dir die geplante Änderung. Erst wenn du sie bestätigst, wird sie gespeichert. Hat sich die Auswahl inzwischen geändert, frage erneut nach der Liste.

Du kannst eine Einstellung auch direkt nennen, etwa „Wechsle zu Build“ oder „Setze das Reasoning auf hoch“. Mit „Welche Denkstufen gibt es?“ hörst du die verfügbaren Stufen.

Du kannst eine Nachricht im Gespräch entwickeln und korrigieren. Sage zum Beispiel „Lass uns das erst besprechen, noch nicht umsetzen“ und später „Setz das jetzt so um, wie wir es besprochen haben“. Der Sprachassistent liest oder versendet keine lokalen Textentwürfe. Wähle Anhänge, Computer und Arbeitsverzeichnis in der Oberfläche aus. Die Arbeit selbst kann weiterhin die zugelassenen Werkzeuge und Dateien nutzen.

„In welchen Sessions waren wir zuletzt aktiv?“ bezieht sich auf bis zu zehn **andere** Chats, sortiert nach letzter Aktivität. Das Gesprächsmodell erhält dafür Titel, Projekt, Status und Zeitpunkt, keine Nachrichten aus diesen Chats. Mit „Prüf das noch einmal“ kannst du die Liste aktualisieren, ohne den Chat zu wechseln. Ältere Chats findest du über ihren Titel. „Was haben wir zuletzt gemacht?“ bezieht sich auf den offenen Chat.

Mit „Gibt es das Projekt Urlaub?“ findest du auch leere Projekte. Frage dann „Welche Chats gibt es dort?“ und wähle aus der Liste mit „Öffne Budget“ oder „Öffne den zweiten“. Haben mehrere Chats denselben Titel, nenne die Position in der Liste. Die Suche allein lässt den aktuellen Chat geöffnet. Bei einem ähnlich klingenden Namen kann MatoLoop nachfragen. Bestätigst du den Vorschlag, setzt MatoLoop deine ursprüngliche Anfrage mit dem richtigen Namen fort.

Bei längeren Listen kann MatoLoop zuerst die Anzahl nennen. Antworte auf das Angebot zum Vorlesen mit „Ja, bitte“ oder sag „Lies mir alle einzeln vor“. Mit „Öffne den zweiten“ wählst du einen Treffer aus der vorgelesenen Liste aus.

Mit „Gibt es eine Session namens Reiseplanung?“ suchst du gezielt, ohne den Chat zu wechseln. Bietet dir MatoLoop an, den gefundenen Chat zu öffnen, warte die Frage ab und bestätige mit „Ja, bitte“. Bei mehreren Treffern kannst du das Projekt oder die Position angeben.

Sage „Öffne die Session Reiseplanung im Projekt Urlaub“. Bei einem eindeutigen Treffer öffnet sich die Session auch auf dem Bildschirm. Bei mehreren Treffern fragt MatoLoop nach. Antworte etwa mit „Die zweite“ oder nenne den Titel. Die Position gilt nur für diese Auswahl. Beim Wechsel bleibt das Gespräch verbunden, der bisherige Auftrag läuft weiter.

Beim internen Sprachstack kannst du die Ansage zur reinen Chat-Auswahl unterbrechen, etwa mit „Öffne den ersten Chat“. Bei Freigaben, verbindlichen Bestätigungen und Rückfragen eines laufenden Auftrags warte dagegen die vollständige Ansage ab.

Sage „Starte einen neuen Chat ohne Projekt“ oder „Starte im Projekt Urlaub einen neuen Chat und vergleiche die Bahnverbindungen nach Bonn“. Du kannst auch ein dort verfügbares Profil nennen. Ist das Projekt leer, bietet dir „Öffne das Projekt Urlaub“ einen neuen Chat an. **Die Auswahl allein legt noch keinen Chat an.** Höre die Frage bis zum Ende und prüfe, ob auch ein erster Auftrag gestartet werden soll. Erst nach deiner Bestätigung legt MatoLoop den Chat an und wechselt hinein. Öffnest du am Bildschirm stattdessen einen neuen Entwurf ohne Session, endet die Sprachverbindung.

**Nachfragen und weitermachen, ohne zu wechseln:** „Wie weit ist die Coding-Session?“ fragt den aktuellen Stand ab. Läuft dort noch Arbeit, hörst du nicht ungefragt das alte Ergebnis. Dafür kannst du ausdrücklich „Lies mir die vorherige Antwort vor“ sagen. Eine Korrektur ergänzt den laufenden Auftrag. Einen separaten Auftrag kannst du mit „Reihe danach die CI-Tests ein“ in die Warteschlange stellen. Sie kann auch während des Gesprächs weiterlaufen. Bei unklarem Ziel nenne den Sessiontitel.

Automatische Hinweise warten auf eine Gesprächspause und das Ergebnis deines Sprachauftrags. Du hörst eine kurze Ansage statt der ganzen Antwort. **Auch andere Anwesende können den Sessiontitel hören.** Sprich dazwischen oder wähle **Sprache stoppen**. Der Hinweis startet nicht von selbst neu.

Auch nach dem Unterbrechen kannst du sagen: „Lies mir das Ergebnis vollständig vor“, „Prüfe dort auch die Tests“ oder „Öffne die Session“. Nur beim Öffnen wechselst du den Chat. „Welche Aufgaben laufen gerade?“ ruft den [Arbeitsstand](chat-und-sessions.md#sessions-mit-befehlen-steuern) ab.

Das Gesprächsmodell kann Routinefortschritte auslassen. Ergebnisse und Fehler können auch dann angesagt werden, wenn der Chat auf einem anderen Gerät geöffnet ist und du deshalb keine Push-Nachricht erhältst. Offene Rückfragen und zulässige Freigaben haben zwischen zwei Vorleseabschnitten Vorrang. Achte auf den Sessionnamen: Du kannst antworten, ohne den geöffneten Chat zu wechseln.

Mit **Fokusmodus** oder „Fokus an“ unterdrückst du nur die automatischen Ansagen aus anderen Sessions. Hintergrundarbeit und normale Benachrichtigungen bleiben unverändert. „Was habe ich verpasst?“ nennt dir auch im Fokus ungelesene Rückmeldungen und jüngste Ergebnisse aus diesem Gespräch, für die keine Push-Nachricht nötig war. Frage erneut nach weiteren Meldungen. „Fokus aus“ lässt neue Hinweise wieder zu, ohne alte automatisch nachzuholen.

Ein „Danke“ hebt den letzten Sessionbezug nicht auf. Beim Wechsel bleiben ein kurzer Gesprächsausschnitt und ein Verweis auf den vorherigen Chat erhalten. Die Chatverläufe bleiben getrennt. Das Gesprächsmodell erhält gekürzte Sessiontitel und zur aktiven Session auch Projekt, Einstellungen, Auftragsstatus, verfügbare Zusammenfassung und kurze neuere Nachrichtenauszüge. Frage zum Beispiel „Wo waren wir stehen geblieben?“.

Mit einem Gesprächsmodell kannst du dich direkt unterhalten, kurze Szenen spielen oder ein Gespräch üben. Sag zum Beispiel: „Wir üben ein Vorstellungsgespräch. Stell mir immer nur eine Frage.“ Dafür braucht es keinen Arbeitsauftrag. Wenn du aus der Übung zu einer echten Aufgabe wechselst, sag das ausdrücklich.

Du kannst eine Abfrage mit einem Auftrag verbinden: „Prüfe, ob in diesem Chat etwas läuft. Falls nicht, recherchiere die Preise für Sonnensegel.“ Das Gesprächsmodell formuliert auch Rückfragen und Statusmeldungen. Bei einer Bestätigung bleiben die Aktion, das Ziel und die Auswahlmöglichkeiten verbindlich. Wenn MatoLoop die Freigabe nicht sicher vorlesen kann, prüfe sie im Chat.

Fehlt eine Information, kannst du sagen: „Schau bitte nach.“ Der Agent im aktuellen Chat kann dafür seine zugelassenen Erinnerungen, Chats und Dienste nutzen. Im Verlauf erkennst du gesprochene Aufträge an **Sprachchat** neben der Uhrzeit. Der Agent erhält den erkannten Wortlaut. Er soll unzusammenhängende Gesprächsreste übergehen, aber Korrekturen und Einschränkungen wie „nur entwerfen, nicht senden“ beachten.

Bezieht sich ein Auftrag auf das Gespräch, etwa „Mach daraus eine Einkaufsliste“, kann das Gesprächsmodell passende Stellen aus dem kurzen Verlauf dieses Chats auswählen. Diese Textstellen werden mit dem Auftrag gespeichert und an den Arbeitsagenten übergeben. Klappe **Gesprächskontext** unter deiner Nachricht auf, um die Auswahl zu prüfen. Das gilt auch für Ergänzungen während der Arbeit und für Realtime Voice.

Das Modell kann sich bei der Auswahl irren. Wiederhole wichtige Einschränkungen direkt im Auftrag. Beim Wechsel in einen bestehenden Chat werden frühere Gesprächsstellen nicht als Auftragskontext mitgeschickt. Für einen neuen Chat kannst du sagen: „Starte im Projekt Urlaub einen Chat und erstelle den Reiseplan wie besprochen.“ Achte auf die Rückfrage zur Übertragung der Gesprächsausschnitte. Sie erteilen keine Freigabe.

Das Gesprächsmodell formuliert Antworten wie am Telefon. Es soll Zahlen, Uhrzeiten und Einheiten so aussprechen, wie du sie im Gespräch verwenden würdest, etwa „minus drei Komma fünf Grad“ statt „−3,5 °C“. Im Chat bleibt die ursprüngliche Antwort stehen. Dafür musst du am Sprachmodell nichts einstellen.

Nummern von Quellenlinks und Listenpunkten lässt MatoLoop beim Sprechen möglichst weg. Prüfe wichtige Zahlen und Termine im Chat. Das Gesprächsmodell kann beim Umformulieren Fehler machen; die gesprochenen Werte werden nicht automatisch mit dem Original verglichen.

Sag zum Beispiel „Lies mir den Text vor“ oder „Erzähl mir eine Geschichte“, um den Text ohne Zusammenfassung zu hören. MatoLoop liest längere Texte in Abschnitten vor. Du kannst jederzeit unterbrechen. Fehlt das Gesprächsmodell oder scheitert die Umformulierung, verwendet MatoLoop den vorlesbaren Originaltext ohne Codeblöcke und Links. Geschützte Inhalte werden nicht ersatzweise vorgelesen.

Der interne Sprachstack pausiert die Wiedergabe, sobald er Sprache erkennt. Bei einem erkannten Nebengespräch oder Störgeräusch beginnt der unterbrochene Abschnitt einer angeforderten Antwort noch einmal. Hör dir unterbrochene Freigabefragen vor dem Antworten erneut vollständig an. Andere Stimmen, ein Echo oder eine Maschine können trotzdem für eine Frage gehalten werden. Wenn du die Wiedergabe unterbrichst, kann der Chat mehr Text enthalten, als du gehört hast.

Whisper über Lemonade kann kurze Schreibhinweise zu Namen, Wohnort, Session, Agenten, Modellen und Antwortoptionen erhalten. Dazu gehören auch der aktuelle Projektname und bis zu zehn zuletzt aktualisierte, aktive Projektnamen. Verwende unter **Über mich** nur den Ortsnamen, keine vollständige Adresse. Bei Freigaben und Bestätigungen oder wenn die Pseudonymisierung den Hinweis verändert, entfällt er. Sprachnachrichten bleiben davon unberührt.

Beim Verlassen der Chatseite, Schließen des Tabs oder Abmelden endet das Browsergespräch. Nach einem Verbindungsabbruch prüfe zuerst im Chat, ob dein letzter Auftrag angekommen ist. Starte das Gespräch bewusst neu. Das Mikrofon verbindet sich nicht automatisch wieder.

### Aufträge und Freigaben im Sprachmodus {#auftrage-und-freigaben-im-externen-realtime-modus}

Arbeit übernimmt der normale Session-Agent mit seinem Modell, Profil, Verlauf, Arbeitsverzeichnis und Werkzeugen. Für Subagenten gelten dieselben Einstellungen wie im Textchat. Du kannst während der Arbeit weiterreden.

Fehlt zum Beispiel nach einem Chatwechsel ein verfügbares Arbeitsmodell, sagt MatoLoop dir das im Gespräch. Wähle ein Arbeitsmodell und wiederhole den Auftrag. Externe Realtime-Modelle brauchen Werkzeugunterstützung. Für die Sprachsteuerung weicht MatoLoop nicht auf das Arbeitsmodell aus.

Eine Automation kann in derselben Session laufen, während du sprichst. Sprachbefehle zum Ergänzen, Freigeben oder Stoppen gelten nicht für die Automation. Ist die Session belegt, sagt MatoLoop dir, dass kein neuer Auftrag gestartet wurde. Wiederhole ihn später; er wird nicht automatisch nachgeholt.

Bei direkter Unterhaltung gibt es keine Warteansage. Bei einem Arbeitsauftrag entscheidet das Gesprächsmodell, ob ein kurzer Hinweis sinnvoll ist. Ein Hinweis während der Übergabe bestätigt noch nicht, dass die Arbeit läuft.

Mit „Bitte keine Zwischenmeldungen mehr“ schaltest du Wartehinweise bis zum Chatwechsel oder Gesprächsende aus. Mit „Bitte wieder Zwischenmeldungen“ schaltest du sie ein. Das ändert nichts an laufenden Aufträgen, Ergebnissen, Freigaben oder Rückfragen.

- **Stand abfragen:** „Was macht er gerade?“ unterbricht den Auftrag nicht.
- **Ergänzen:** „Berücksichtige auch die Datenbankabfragen“ ergänzt den laufenden Auftrag.
- **Profil wechseln:** Wähle das Profil unter der Kugel. Für Git-Workflows nutze den ausdrücklichen Slash-Befehl im Textchat. Gesprochene Sätze werden nicht in Git-Befehle übersetzt.

Zum Abbrechen wähle nach dem Auflegen **Agent-Anfrage stoppen** im Chat oder sage zum Beispiel „Stoppe den Auftrag in Coding“. Hör die Rückfrage vollständig an und bestätige nur, wenn der Sessiontitel stimmt. Die Bestätigung gilt nur für diesen laufenden Auftrag. **Sprache stoppen** unterbricht nur die Wiedergabe. Bereits ausgeführte Aktionen werden nicht rückgängig gemacht.

Bei einer Bestätigung hörst du die konkrete Aktion als Frage. Bei einer Werkzeugfreigabe hörst du zusätzlich die Auswahl „Einmal erlauben“ oder „Ablehnen“. Bei einer neuen Erinnerung liest MatoLoop den zu speichernden Text vor. Mit „Warum brauchst du das?“ oder „Was genau willst du speichern?“ kannst du nachfragen. Das erlaubt noch nichts. Nach der Erklärung hörst du die Freigabe erneut.

Lass die Frage vollständig abspielen. Antworte innerhalb von 20 Sekunden direkt auf die angesagte Aktion, etwa mit „Einmal erlauben“ oder „Ablehnen“. MatoLoop prüft sowohl die Ansprache als auch den erkannten Wortlaut. **Ein einfaches „Ja“ erteilt keine Werkzeugfreigabe.** Nach einer Unterbrechung oder einem Themenwechsel musst du die Anfrage erneut prüfen.

**Eine Sprachfreigabe kann auch eine Löschung erlauben.** MatoLoop prüft nicht, wer spricht. Nutze Sprachfreigaben nur, wenn keine anderen Stimmen oder Aufnahmen dazwischenkommen können. Wenn du das Ziel nicht eindeutig verstanden hast, lehne ab oder prüfe die Anfrage am Bildschirm.

Auch kurze, eindeutig vorlesbare Session-Übergaben und das Anlegen eines Projekts kannst du einmalig bestätigen. Kann MatoLoop die nötigen Angaben nicht vollständig und unverändert vorlesen, prüfe die Anfrage am Bildschirm. Das gilt auch für Administratorrechte, Zugangsdaten, geschützte Lesezugriffe, die Freigabe privater Daten und die Prüfung von Skill-Entwürfen. Per Sprache erteilst du keine pauschale Erlaubnis für den laufenden Auftrag oder die ganze Session. Das gilt auch in [CarPlay](anmeldung-und-oberflaeche.md#carplay-einrichten).

Bei einer Rückfrage hörst du die Optionen mit Nummern. Nenne die Nummern oder die Begriffe. Sind mehrere und eigene Antworten erlaubt, kannst du sie kombinieren: „Zwei und fünf und Musik“. Bei Freitext sprichst du deine Antwort direkt aus. Sprich keine Zugangsdaten ein.

Mit „Wiederhole die Frage“ hörst du die Auswahl erneut. „Frage zwei“ springt zurück. Du kannst nachfragen oder deine Auswahl ergänzen, etwa mit „Nimm Sport noch dazu“. „Stopp“ lässt die Frage offen. „Frage abbrechen“ fordert eine Bestätigung an, bevor die Rückfrage abgelehnt wird.

Hör dir die Zusammenfassung vollständig an und bestätige mit „Ja, bitte“. Du kannst die Antworten auch korrigieren. Bestätigst du zu früh, liest MatoLoop die Zusammenfassung erneut vor. Muss der Arbeitsagent etwas klären, fragt MatoLoop vor der Weitergabe nach. **Die Weitergabe ersetzt die offene Frage** und übermittelt deine bisherigen Antworten als Entwurf.

Offene Freigaben erkennst du am orangefarbenen Ring um die Kugel. Du kannst die Anfrage direkt in der Sprachansicht prüfen und dort auch per Taste entscheiden. Falls auf einem kleinen Bildschirm nicht alles sichtbar ist, scrolle nach unten.

Angenommene Aufträge laufen nach Gesprächsende oder Verbindungsverlust weiter. Ergebnisse erscheinen direkt im Chat, auch wenn der Sprachmodus bereits beendet ist. Das Löschen dieses Chats oder seines Projekts beendet die laufenden Aufträge nach den normalen Sessionregeln. Ein Backend-Neustart unterbricht aktive Arbeit nach den normalen Sessionregeln.

Das Gesprächsmodell formuliert auch kurze schriftliche Ergebnisse fürs Hören und fasst längere Arbeitsberichte zusammen. Du kannst währenddessen weiterreden. Im Chat bleibt die vollständige Antwort mit Quellen erhalten. Auf Wunsch kannst du dir den vorlesbaren Text auch vollständig vorlesen lassen. Die gesprochene Fassung kann vom Originaltext abweichen.

Sprichst du dazwischen, hält MatoLoop die laufende Antwort an. Mit „Erzähl weiter“ geht es beim letzten nicht vollständig abgespielten Abschnitt weiter. Ein Teil davon kann sich wiederholen. Bei einem erkannten Störgeräusch spricht MatoLoop von selbst weiter, außer bei automatischen Hinweisen.

Korrigierst du eine Suche oder möchtest du stattdessen etwas anderes, liest MatoLoop die überholte Antwort nicht mehr automatisch vor, sobald es den Bezug erkannt und den Auftrag angenommen hat. Unabhängige Ergebnisse bleiben verfügbar. Die Änderung der Ansage stoppt keine Arbeit und löscht nichts im Chat.

## Mediengenerierung

Für das OpenAI-kompatible Bildmodell mit der Modell-ID `Qwen-Image-2.1-Turbo`
erhält der Agent getrennte Formulierungshinweise zum Erzeugen und Bearbeiten.
Bei mehreren Referenzen benennt er deren Rollen in Upload-Reihenfolge als
`<image1>`, `<image2>` usw. Wortgetreu vorgegebene Prompts bleiben unverändert.
Andere Modell-Aliase erhalten diese Hinweise nicht automatisch.

Je nach Provider, Modellfähigkeiten und Rechten des gewählten Agentenprofils kann der Agent Bilder, Sprache oder Audio erzeugen und Bilder bearbeiten. Dauerhafte erzeugte oder bearbeitete Bilder, QR-Codes, Sprach- und Audioausgaben, abgerufene Bilder, gerenderte PDF-Seiten sowie OpenSCAD-Exporte werden als verwaltete Dateien mit gespeicherten Vollversionen abgelegt. Die jeweilige Nachricht verweist auf genau diese Version. Normales Bearbeiten, Verschieben und das Aktivieren einer anderen Version erhalten diesen Verweis; das Löschen der vollständigen verwalteten Datei macht ihn unbrauchbar.

Die Bearbeitung eines einzelnen, bereits erzeugten Bildes ergänzt dessen Versionsverlauf. Ein hochgeladenes oder heruntergeladenes Original sowie mehrere gemeinsam bearbeitete Quellen bleiben unverändert; das Ergebnis wird als neue Datei gespeichert.
