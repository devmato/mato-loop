# Anhänge, Diktat und Medien

## Nachrichtenanhänge

Du kannst Dateien über Dateiauswahl oder Zwischenablage anhängen oder direkt auf die Nachrichteneingabe ziehen. Beim Ziehen von Dateien zeigt die Eingabe **Dateien hier ablegen** an; nach dem Ablegen erscheinen sie als Anhänge im Entwurf und werden erst beim Senden hochgeladen. Anzahl, Einzelgröße und Gesamtgröße legen Administratoren unter **Administration > Instanzlimits** fest. Browserlokale Anhangsentwürfe bleiben über alle Sessions zusammen auf 256 MiB begrenzt.

Uploads und Dokumentableitungen gehören zur jeweiligen Session. Das Original bleibt zum Download verfügbar. Der Agent kann Dokumenttext ab der zuletzt angezeigten Zeile weiterlesen, ohne dafür PDF-Seiten als Bilder zu laden. Bereits an das Modell gesendete Textauszüge bleiben Teil des Chatkontexts, auch wenn du die Quelldatei änderst oder löschst.

Unterstützen Chatmodell und Provider das Format, erhält das Modell Bilder, Audio, Video, PDF oder Office-Dokumente direkt im Gespräch. So kannst du zum Beispiel nach einem bestimmten Akkord fragen, ohne den Titel erneut anzuhängen. Auch ein später gewähltes kompatibles Modell kann die Medien erhalten. Sprachnachrichten gehen standardmäßig als Transkript in den Chat. **Binärdaten werden nicht pseudonymisiert.** Wenn du nur einen Ausschnitt eines vertraulichen Dokuments teilen möchtest, sende nur diesen Ausschnitt.

Im Modellkontext bleiben bis zu acht Medien mit zusammen höchstens 50 MiB, davon höchstens vier Dateien, die keine Bilder sind. Bilder und Dokumente teilen sich bis zu 20 MiB und 100 Seiten oder Bilder. Ist der Platz ausgeschöpft, fällt zunächst die ältere Hälfte aus dem Modellkontext, bei Bedarf mehr. Passt ein hochgeladenes Dokument nicht vollständig in den Kontext, erhält das Modell nach Möglichkeit einen Textauszug. Die Originaldateien bleiben erhalten. Der Agent kann sie erneut lesen; der Dateiname allein lädt sie nicht nach.

## Bildverarbeitung

Liest ein reines Textmodell eine Bilddatei, kann das konfigurierte Vision-Modell das Bild anhand deiner aktuellen Frage beschreiben. Das gilt auch für ein öffentliches Vision-Modell in einem privaten Chat. Unter **Lese Datei** siehst du, welches Modell die Bildbeschreibung erstellt hat.

Browser-Screenshots und die für ein bildfähiges Chatmodell gelesenen Bilder und PDF-Seiten bleiben als interne Anhänge in der jeweiligen Session. Sie erscheinen nicht als eigene Download-Ergebnisse. Du kannst im Chat nachfragen, ohne die Aufnahme zu wiederholen. Auch ein später gewähltes bildfähiges Modell kann diese Bilder erhalten.

Ohne direkte PDF-Unterstützung zeigt die Vorschau bis zu vier Seiten vollständig, bei längeren Dokumenten zunächst die erste Seite. Scheitert das Speichern, erhält das Modell den verfügbaren Text und einen Hinweis, aber kein Seitenbild. Bitte den Agenten dann bei Bedarf, die betreffende Seite erneut zu lesen. Für ein reines Textmodell kann das konfigurierte Vision-Modell die Seiten auswerten. Das gilt auch für ein öffentliches Vision-Modell in einem privaten Chat.

PDFs lassen sich im gemeinsamen Dateiviewer öffnen. Die Anzeige verwendet den PDF-Viewer deines Browsers. Wenn dieser keine eingebettete Vorschau unterstützt, stehen **PDF separat öffnen** und der Download zur Verfügung.

Bei einer Bildbearbeitung speichert MatoLoop sowohl die unmittelbaren Quellen als auch eine kontrollierte Ursprungslinie. Wenn du eine Bearbeitung derselben Bildlinie für die Session freigibst, können daraus erzeugte Bilder erneut bearbeitet werden, ohne bei jedem Zwischenergebnis nachzufragen. Andere Bilder, Sessions, Modelle oder Vertrauenslevel bleiben von dieser Freigabe getrennt.

Externe Markdown-Bilder werden nicht automatisch geladen. Du entscheidest je Ursprung und Session, ob der Browser die externe Ressource abrufen darf.

## QR-Codes

Der Agent kann QR-Codes lokal und ohne Bildgenerator als scannbare PNG-Datei erzeugen. Zum Lesen hänge ein Bild mit einem QR-Code an und formuliere einen kurzen Auftrag. Die Verarbeitung findet lokal statt; QR-Bilder und codierte Inhalte werden dafür nicht an einen Medienprovider gesendet.

## Sprachnachrichten

Die Mikrofontaste startet die Aufnahme mit Browserberechtigung. Stoppen hängt sie automatisch an den Entwurf; sie endet spätestens nach fünf Minuten. Dort kannst du sie anhören oder entfernen. Scheitert das Anhängen an den Grenzen, bieten **Anhängen**, **Herunterladen** und **Verwerfen** eine Wiederaufnahme bzw. Sicherung. Innerhalb der Grenzen sind mehrere Aufnahmen möglich.

Während der Aufnahme hält MatoLoop den Bildschirm nach Möglichkeit eingeschaltet und gibt ihn beim Stoppen oder Abbrechen wieder frei. Unterstützt der Browser dies nicht oder lehnt das Gerät es ab, bleibt die Aufnahme nutzbar. Manuelles Sperren oder ein Appwechsel kann die Aufnahme weiterhin unterbrechen; das Wachhalten ermöglicht keine garantierte Hintergrundaufnahme.

Beim Senden wird das Original gespeichert und bei verfügbarer Transkription der erkannte Text ergänzt. Das Transkriptionsmodell wählst du unter **Standardmodelle > Transkription**, nicht am Agentenprofil. Diese ausdrückliche Benutzeraktion erzeugt keine weitere Tool-Freigabe; technisch deaktivierte Transkription bleibt deaktiviert. Aufnahme und Versand funktionieren auch ohne Transkription, und Fehler lassen das Original erhalten. [Azure Speech](provider-und-modelle.md#azure-speech) ist eine mögliche Transkriptionsquelle; dabei wird das Originalaudio an Azure übertragen.

Gesendete Aufnahmen besitzen einen Audioplayer und einen Download der Originaldatei. Nur das Originalaudio wird dauerhaft gespeichert. Für Transkription und Wiedergabe erzeugt MatoLoop bei Bedarf vorübergehend eine WAV-Datei aus dem geprüften Original, ohne der Session eine doppelte Datei hinzuzufügen. Ältere WAV-Begleitdateien bleiben wegen bestehender Dateiverweise gespeichert, werden für Wiedergabe und Transkription aber nicht mehr benötigt. Das Modell kann später erneut auf den Anhang zugreifen, auch für eine weitere Transkription. Wenn du eine Nachricht wieder in den Entwurf übernimmst, bleibt das Audio erhalten; ein bereits enthaltenes erfolgreiches Transkript wird beim erneuten Senden nicht nochmals angehängt.

Verhindert eine Anhangsgrenze das Hinzufügen, bleibt die Aufnahme für einen weiteren Versuch, einen Download oder das ausdrückliche Verwerfen verfügbar. Beim Wechsel der Session bleiben fertige Aufnahmen im ursprünglichen Entwurf erhalten. Ungesendete Aufnahmen sind Entwürfe im Browserspeicher und keine serverseitigen Sessiondateien; eingereihte Nachrichten verwenden den dauerhaften Browser-Postausgang.

## Audio und Video analysieren

Hänge die Datei an oder nenne ihren Pfad auf dem ausgewählten Computer. Frag zum Beispiel: „Wann setzt die Musik ein?“ Audiodateien bis 120 Sekunden und 25 MiB können direkt in den Chat gelangen. Längere Aufnahmen kann der Agent abschnittsweise analysieren. Unter **Lese Datei** erkennst du an **Direkt im Chatkontext**, dass die Datei für das Chatmodell bestimmt ist. Bei einer **separaten Audioanalyse** erhält der Chat dagegen eine Beschreibung.

Die Leserechte deines Profils gelten für alle Dateiformate, auch in **Plan** und **Build**. Kann das aktive Modell die Aufnahme nicht selbst auswerten, nutzt MatoLoop das passende Hilfsmodell aus **Standardmodelle**. Es erhält die Aufnahme oder Ausschnitte davon und deine aktuelle Frage. Mit der [Modellwahl](freigaben-und-datenfreigabe.md#was-du-mit-der-modellwahl-freigibst) gibst du diese Verarbeitung auch für ein öffentliches Hilfsmodell frei.

Für eine Abschrift frag zum Beispiel: „Transkribiere diese Aufnahme wortgetreu.“ Steht für Audio nur ein Transkriptionsmodell zur Verfügung, erhält der Chat ein Transkript. Daraus lassen sich Musik und Hintergrundgeräusche nicht verlässlich bestimmen.

Bei Videos ohne passende native Videounterstützung nutzt MatoLoop ausgewählte Einzelbilder. Standardmäßig erhältst du eine Übersicht. Frag zum Beispiel nach einer Schritt-für-Schritt-Anleitung oder nach Zeitstempeln, wenn du eine dichtere Bildauswahl brauchst.

Kann das Videomodell die Tonspur nicht selbst auswerten, brauchst du zusätzlich ein Modell unter **Standardmodelle > Transkription**. Die Berechtigung **Transkriptionsdienst beim Lesen nutzen** gilt nur für den separaten Dienst, nicht für Modelle mit eigener Audioverarbeitung. Der globale Schalter **Transkriptionsdienst aktivieren** unter **Tools > Tool-Einstellungen > Globaler Standard** betrifft auch Sprachnachrichten und Diktat.

## Echtzeit-Sprachgespräche

Richte einen [Realtime-Provider](provider-und-modelle.md#azure-openai-realtime-und-openai-realtime) oder einen [internen Sprachstack](provider-und-modelle.md#internen-sprachstack-einrichten) ein. Dein Browser benötigt Mikrofonzugriff über HTTPS oder `localhost`. Externe Realtime-Dienste nutzen WebRTC, der interne Stack nutzt Web Audio.

Dein Mikrofon-Audio geht an den Realtime-Dienst oder über MatoLoop an das im internen Stack konfigurierte Transkriptionsmodell. Es lässt sich nicht textlich pseudonymisieren. Im internen Stack erhält das konfigurierte Chatmodell den Gesprächskontext und das konfigurierte Sprachausgabemodell den Antworttext. MatoLoop weicht dabei nicht auf andere Modelle aus. MatoLoop speichert den Textverlauf, keine Audioaufnahme; für die Aufbewahrung beim Provider gelten dessen Einstellungen. Gespräch und Transkription können Kosten verursachen.

1. Öffne eine normale Session und wähle die blaue Headset-Taste **Sprachmodus starten**. Sie erscheint bei leerem Entwurf anstelle der Sendetaste, sobald ein nutzbares Echtzeit-Modell geladen ist. Ohne verfügbares Modell sowie bei Text, Anhängen, Zitaten oder einer laufenden Aufnahme bleibt die Sendefunktion erhalten. Der Sprachmodus startet direkt mit dem unter **Standardmodelle > Echtzeit-Sprachmodus** konfigurierten Modell und dessen Stimme, ohne Auswahldialog. Dieses Modell muss verfügbar sein. Ist kein Standard gesetzt, verwendet MatoLoop das erste verfügbare Realtime-Modell. Ein anderer laufender Agentenauftrag muss vorher beendet werden; bei einem Sprachauftrag kannst du das Gespräch erneut starten. Ohne bestehende Session legt MatoLoop eine normale Session an.
2. Erteile gegebenenfalls die Browserberechtigung für das Mikrofon. Das Mikrofon bleibt bis zum vollständigen Verbindungsaufbau ausgeschaltet.
3. Sprich nach **Ich höre zu**. Du kannst die Antwort durch Sprechen unterbrechen oder **Sprache stoppen** wählen. Das stoppt die Sprachausgabe, nicht einen bereits angenommenen Auftrag.
4. Mit **Stummschalten** schaltest du nur dein Mikrofon aus; **Mikrofon an** aktiviert es wieder. Die Sprachausgabe und bereits angenommene Aufträge laufen weiter. **Zum Textchat** oder **Gespräch beenden** beendet die Sprachverbindung. Normale Textnachrichten sind erst nach Gesprächsende wieder möglich.

Während des Gesprächs hält MatoLoop den Bildschirm nach Möglichkeit eingeschaltet und gibt ihn beim Gesprächsende wieder frei. Das funktioniert auch in einer zum iPhone-Home-Bildschirm hinzugefügten Webapp ab iOS 18.4 über HTTPS. Lehnt das Gerät es etwa wegen des Stromsparmodus ab oder unterstützt der Browser es nicht, bleibt der Sprachchat nutzbar. Prüfe bei Bedarf die automatische Bildschirmsperre in den Geräteeinstellungen. Manuelles Sperren oder ein Appwechsel beendet weiterhin die Sprachverbindung; das Wachhalten ermöglicht kein Hintergrundgespräch.

Der Sprachmodus antwortet auf Deutsch. Die tatsächliche Aussprache hängt vom Modell und der Stimme ab. Auch ein öffentliches Modell kann einen begrenzten Textausschnitt dieses Chats und seine Kontextnotizen erhalten. Beim externen Realtime-Dienst können Antworten auf Sprachaufträge dazukommen. Anhänge und vollständige Tool-Ergebnisse werden nicht automatisch übernommen. Erkennung und Transkription können ungenau sein. Im Chat steht bei abgebrochenen Antworten, dass erzeugter Text möglicherweise nicht vollständig gehört wurde.

Beim Sessionwechsel, Ausblenden des Tabs, Verlassen der Seite oder Abmelden endet die lokale Sprachverbindung; das Mikrofon verbindet sich nicht automatisch neu. Bei einem Fehler prüfst du den Hinweis im Chat und startest das Gespräch bewusst erneut. Damit ist dieser Modus kein Hintergrundmikrofon und keine Audioaufzeichnung.

### Aufträge und Freigaben im externen Realtime-Modus

Der interne Sprachstack führt nur das Gespräch. Er startet keine Agentenaufträge, erteilt keine Freigaben und liest keine Auftragsergebnisse vor. Nutze dafür den Textchat oder ein externes Realtime-Modell.

Bitte für Arbeiten ausdrücklich den Agenten, etwa im Internet zu suchen. Der Auftrag läuft hier im selben Chat; eine andere Session ist nicht nötig. Höchstens ein Sprachauftrag läuft gleichzeitig. Profilbeschränkungen bleiben erhalten: **Plan** darf nicht durch einen Sprachauftrag zu **Build** werden.

Bei einer einfachen Freigabe fragt MatoLoop im Sprachgespräch kurz, ob die angezeigte Aktion einmal ausgeführt werden darf. Antworte mit „Ja“, „Nein“ oder „Ich brauche mehr Informationen“. MatoLoop prüft die konkrete Freigabe im Hintergrund erneut und erlaubt oder lehnt genau diese Aktion ab. Mit „mehr Informationen“ erhältst du eine ausführlichere mündliche Zusammenfassung. Eine Freigabe für eine ganze Session ist per Sprache nicht möglich.

Sensible Freigaben bleiben im Chat: Administratorrechte, Secrets, vertrauliche Datenfreigaben, Löschvorgänge, Skill-Erstellung oder -Änderung und Session-Übergaben können per Sprache nicht erlaubt werden. Das gilt ebenfalls, wenn das verwendete Sprachmodell nicht privat ist. Du kannst solche Anfragen per Sprache weiterhin ablehnen oder um eine Erläuterung bitten; die Zustimmung erfolgt dann im Chat. Strukturierte Rückfragen bleiben ebenfalls im Chat. **Stoppen** auf der Auftragskarte beendet den Auftrag bestmöglich; bereits ausgeführte Aktionen werden nicht rückgängig gemacht.

MatoLoop entscheidet zunächst ohne Sprachausgabe, ob ein Auftrag nötig ist, und nimmt ihn vor der gesprochenen Bestätigung an. Während der Bestätigung kann die Arbeit bereits laufen. Auch direkte Gesprächsantworten durchlaufen diese zusätzliche Entscheidungsphase. Erfolgreich abgeschlossene Sprachaufträge verschwinden nach fünf Sekunden aus der Liste; ihre Ergebnisse bleiben im Chat. Fehlgeschlagene Aufträge und offene Freigaben oder Rückfragen bleiben sichtbar.

Angenommene Aufträge laufen nach Gesprächsende oder Verbindungsverlust weiter. Ergebnisse erscheinen direkt im Chat, auch wenn der Sprachmodus bereits beendet ist. Das Löschen dieses Chats oder seines Projekts beendet die laufenden Aufträge nach den normalen Sessionregeln. Ein Backend-Neustart unterbricht aktive Arbeit nach den normalen Sessionregeln.

Der Sprachagent erhält verfügbare Ergebnisse automatisch oder bei einer Statusabfrage und soll deine Frage anhand dieser Ergebnisse beantworten, einschließlich wichtiger Einschränkungen, Quellen und Informationsstand. Private Ergebnisse bleiben im Chat, wenn sie nicht an den gewählten Sprachprovider übermittelt werden dürfen; der Sprachmodus weist dann darauf hin. Fehlende Antworttexte oder gekürzte Auszüge werden ausdrücklich gekennzeichnet.

## Mediengenerierung

Für das OpenAI-kompatible Bildmodell mit der Modell-ID `Qwen-Image-2.1-Turbo`
erhält der Agent getrennte Formulierungshinweise zum Erzeugen und Bearbeiten.
Bei mehreren Referenzen benennt er deren Rollen in Upload-Reihenfolge als
`<image1>`, `<image2>` usw. Wortgetreu vorgegebene Prompts bleiben unverändert.
Andere Modell-Aliase erhalten diese Hinweise nicht automatisch.

Je nach Provider, Modellfähigkeiten und Rechten des gewählten Agentenprofils kann der Agent Bilder, Sprache oder Audio erzeugen und Bilder bearbeiten. Dauerhafte erzeugte oder bearbeitete Bilder, QR-Codes, Sprach- und Audioausgaben, abgerufene Bilder, gerenderte PDF-Seiten sowie OpenSCAD-Exporte werden als verwaltete Dateien mit gespeicherten Vollversionen abgelegt. Die jeweilige Nachricht verweist auf genau diese Version. Normales Bearbeiten, Verschieben und das Aktivieren einer anderen Version erhalten diesen Verweis; das Löschen der vollständigen verwalteten Datei macht ihn unbrauchbar.

Die Bearbeitung eines einzelnen, bereits erzeugten Bildes ergänzt dessen Versionsverlauf. Ein hochgeladenes oder heruntergeladenes Original sowie mehrere gemeinsam bearbeitete Quellen bleiben unverändert; das Ergebnis wird als neue Datei gespeichert.
