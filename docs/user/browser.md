# Browser verwenden

Mit der Browser-Integration bedienst du gemeinsam mit dem Agenten Webseiten im selben Chat-Browser. Sie benötigt einen eigenen verbundenen Linux-, Windows- oder Apple-Silicon-Mac. Native Agents und Linux-Docker-Agents bieten dieselbe Bedienung.

## Browser einrichten

1. Lege unter **Einstellungen > Integrationen > Verbindungen** eine persönliche Browserverbindung an und wähle den Computer.
2. Docker-Agents enthalten die Laufzeit bereits. Bei nativen Agents starte bei Bedarf **Browser einrichten**. Unter Linux bestätige benötigte Systempakete ausdrücklich. Unter Windows und macOS läuft die Einrichtung ohne weitere Eingaben und ohne Administratorrechte im Konto des Agents. Die schreibgeschützte Fortschrittsausgabe lässt sich nach dem Schließen erneut öffnen. macOS benötigt dafür kein Homebrew.
3. Wähle denselben Computer in der Session und erlaube die Verbindung für das gewünschte Profil. Plan, Build, Interactive und Sysadmin schließen Integrationen standardmäßig aus.
4. Öffne **Control Center > Browser** oder bitte den Agenten, eine Webseite aufzurufen.

Browser-Tools starten die Laufzeit auch ohne geöffnete App. Beim ersten Einsatz in einer Session erscheint der **Browser** als Tab, ohne das Control Center zu öffnen oder den aktiven Tab zu wechseln. Wenn du den Browser-Tab schließt, kannst du ihn bei Bedarf über den Launcher wieder hinzufügen. Abgelehnte Hostpakete können die Funktion unverfügbar lassen.

Native Agents laden die private Python-Umgebung für den Browser, Playwright und Chromium erst bei der Einrichtung. Hast du den Browser schon eingerichtet, kann das erste Update die neue Umgebung einmalig nachladen. Spätere Updates verwenden sie weiter, solange die Abhängigkeiten passen. Das Update prüft Chromium vor der Aktivierung. Fehlen zusätzliche Systempakete, bleibt die bisherige Agent-Version aktiv. Kläre die fehlenden Pakete vor einem erneuten Update und bestätige ihre Installation ausdrücklich.

## Desktop-Ansicht

Öffnest du den Browser in der Desktop-App mit dem lokalen Agent unter demselben Benutzerkonto, kann die Webseite direkt im Fenster laufen (**Nativ**). Mit einem entfernten Computer, Docker oder einem bereits ohne Desktop gestarteten Browser bleibt es bei der Bildübertragung (**Streaming**).

Unter **Weitere Browseraktionen** siehst du den Modus und bei Streaming einen Hinweis zur Ursache. **Native Ansicht erneut versuchen …** verbindet die Ansicht neu, wenn der Browser schon nativ läuft. Andernfalls fragt die App vor einem Neustart für alle Ansichten des Chats nach. Sichere offene Eingaben vorher.

Die Desktop-Ansicht teilt sich die Tabs mit dem Agenten, aber nicht die Website-Anmeldungen des normalen Agent-Browsers. Die Adressen können wiederhergestellt werden. Nach dem Beenden der Desktop-App oder Schließen des Chat-Browsers musst du dich auf Webseiten gegebenenfalls neu anmelden. Pop-ups und Gerätezugriffe sind in der Desktop-Ansicht gesperrt.

## Webseiten bedienen

Adressfeld, Tabs, Zurück, Vorwärts und Neuladen funktionieren wie in einem Browser. Native Browsermenüs und DevTools sind nicht enthalten. Die blaue Linie markiert den angezeigten Tab. Im Adressfeld siehst du **Du steuerst** oder **Agent steuert**. Solange der Agent arbeitet, markiert ein Punkt seinen Arbeitstab. Klicken auf der Webseite, Tippen, Neuladen und Schließen sind dann gesperrt.

Mit einem aktuellen Agent kannst du währenddessen andere Tabs unter **Nur Ansicht** ansehen. **Zum Arbeitstab** folgt wieder dem aktiven Tab, ohne die Arbeit des Agenten zu unterbrechen. Mit **Tab übernehmen** kannst du nach der Browseraktion stattdessen im angesehenen Tab weiterarbeiten.

Markiere Text mit Maus oder Tastatur und verwende **Strg/Cmd+C** und **Strg/Cmd+V**. Einfügen verwendet das zuvor gewählte Websitefeld und bietet bei Bedarf einen Ausweichdialog. Kopieren übernimmt die Auswahl direkt; eigene Kopierfunktionen einer Website werden nicht emuliert. Nur Text unter 16 KiB wird übertragen.

**Tab/Umschalt+Tab** wechselt Websitefelder. **Strg/Cmd+L**, **Strg/Cmd+T/W** und **Strg/Cmd+R** öffnen das Adressfeld, öffnen/schließen Tabs und laden neu. Manche lokalen Browser behalten eigene Tastenkürzel, etwa zum Tabwechsel, für sich.

### Verbindung wiederherstellen

Beim Zurückwechseln zu einer Session und bei kurzen Verbindungsabbrüchen bleibt das letzte Bild sichtbar, wenn eins vorliegt. Im Adressfeld steht **Verbinde …**, bis das Livebild da ist. Die Browser-App verbindet sich bis zu dreimal automatisch mit demselben laufenden Browser, ohne die Seite neu zu laden oder Eingaben zu wiederholen. Zugeklappte Ansichten pausieren die Versuche.

Ist die Browserlaufzeit nicht mehr vorhanden, öffnet MatoLoop die gespeicherten Webadressen automatisch in einem neuen Browser. Beim ersten Start durch ein Browser-Tool lädt MatoLoop die Seiten erst nach der Freigabe. Mit einem aktuellen Agent können Website-Anmeldungen auf dem ausgewählten Computer erhalten bleiben. Abgelaufene Anmeldungen und ungespeicherte Eingaben kommen nicht zurück. Scheitert die Verbindung, klicke in der Browseransicht auf **Erneut verbinden**; du musst die WebUI nicht neu laden.

### Dateien hochladen und herunterladen

Klicke zuerst das Datei-Uploadfeld der Website an und wähle dann **Datei hochladen** aus Ablage oder Computer-Dateien. Falls das Websitefeld nicht mehr offen ist, erlaubt **Datei einsetzen** einen erneuten Versuch.

Downloads landen in der **Session-Ablage** und bleiben nach dem Schließen des Browsers erhalten. Computerdateien werden weder verschoben noch gelöscht; Arbeitsverzeichnisse werden nicht synchronisiert. Pro Transfer sind bis zu 1 GiB möglich, soweit niedrigere Instanzlimits und dein Speicherkontingent es erlauben. Vorschau und Verarbeitung haben eigene Grenzen.

Unter Windows wird die Downloadgröße erst nach Abschluss geprüft. Halte ausreichend freien Speicher für laufende Downloads bereit; die Transfergrenze begrenzt deren vorübergehenden Platzbedarf nicht.

## Web-Apps beim Coding prüfen

Starte den Entwicklungsserver im richtigen Arbeitsordner und gib dem Agenten seine URL. Er kann die App mit Playwright bedienen, Fehler nachstellen und Änderungen anhand von Seitenzustand und Screenshots prüfen. Über dieselbe Browseransicht kannst du selbst eingreifen. Dauerhafte Playwright-Tests im Projekt bleiben davon unabhängig.

**Screenshots des Agenten bleiben als [interne Bildanhänge](anhaenge-und-medien.md#bildverarbeitung) im Chat.** Blende vertrauliche Inhalte vor der Aufnahme aus. Die Live-Ansicht wird nicht als Bildverlauf gespeichert.

Die URL muss vom ausgewählten Computer aus erreichbar sein. `localhost` bezeichnet diesen Computer, bei Docker-Agents den Agent-Container. Ein Server auf deinem Entwicklungsrechner ist dadurch nicht automatisch erreichbar.

## Rechte und Risiken

**Browser verwenden** umfasst Lesen, Navigation, Bedienung und JavaScript innerhalb der Webseite. Build, Interactive und darauf basierende Profile erlauben dies standardmäßig automatisch, außer bei **Alles bestätigen**. Allgemein, Plan und Sysadmin fragen standardmäßig nach. Eigene Verbindungs- und Profilregeln gehen vor.

**Browser-Python ausführen** benötigt zusätzlich ein eigenes Recht. Build, Interactive und darauf basierende Profile erlauben auch Python standardmäßig automatisch, außer bei **Alles bestätigen**. Andere Profile fragen nach; eigene Verbindungs- und Profilregeln gehen vor. Eine gewöhnliche Browserfreigabe erlaubt kein Python. Datei- und Secret-Tools behalten ihre eigenen Rechte; Browser-Python ist jedoch keine Sandbox und kann mit den Rechten des Browserprozesses direkt auf Betriebssystemressourcen zugreifen.

!!! warning "Website-Aktionen können Daten ändern"
    Ein automatisch erlaubter Klick oder JavaScript kann absenden, kaufen oder löschen. **Automatisch außer Löschen** verhindert das nicht. Freigegebenes Python kann außerdem Dateien, Prozesse, Netzwerk und andere Browserdaten mit den Rechten des Browserprozesses erreichen. Getrennte Chat-Browser sind keine Betriebssystem-Sandbox.

## Browser stoppen oder schließen

- **Laden stoppen** beendet das manuelle Seitenladen.
- **Agent-Anfrage stoppen** im Chat beendet den Agentenlauf auch während eines Browserbefehls. Wenn das Control Center den Chat verdeckt, schließ es zuerst.
- Wenn du das Control Center zuklappst oder zu einer anderen App wechselst, läuft der Browser weiter.
- **Browser schließen** beendet die Laufzeit und verwirft ungespeicherte Website-Eingaben. Auf aktuellen Agents bleiben Tabs und das Browserprofil erhalten; gespeicherte Downloads bleiben immer in der Session-Ablage.

Jeder Chat besitzt pro Computer ein eigenes Browserprofil. Mehrere Ansichten desselben Chats teilen den Browser, andere Chats aber weder Cookies noch Tabs oder Anmeldungen.

Abbruch macht bereits ausgeführte Website-Aktionen nicht rückgängig. Prüfe vor dem Wiederholen einer unklaren Änderung zuerst den tatsächlichen Websitezustand.

## Browserdaten löschen

**Browser aus Session entfernen** (× am Browser-App-Tab) beendet nach Rückfrage den Browser und löscht das Profil mit Tabs und Website-Anmeldungen auf dem ausgewählten Computer. Profile desselben Chats auf anderen Computern und bereits in die Session-Ablage übertragene Downloads bleiben erhalten.

Im **Papierkorb** bleibt das Browserprofil erhalten. Beim endgültigen Löschen einer Session oder eines Projekts, auch nach Ablauf der Aufbewahrungsfrist, bereinigt MatoLoop die erfassten Profile automatisch. Ist ein Computer offline, bleibt die Bereinigung vorgemerkt, bis ein erreichbarer, kompatibler MatoLoop Agent sie ausführen kann. Nicht erfasste Altprofile auf früher verwendeten Computern können zurückbleiben.
