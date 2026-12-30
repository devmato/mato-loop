# Tool-Rechte konfigurieren

Hier legst du fest, was der Agent automatisch ausführen darf und wann er fragen muss. Möchtest du eine einzelne Anfrage beantworten oder widerrufen, lies [Freigaben und Datenfreigabe](freigaben-und-datenfreigabe.md). Dienste verbindest du unter [Integrationen einrichten](integrationen.md).

## Freigabeverhalten wählen {#globale-tool-vorgaben-anwenden}

1. Öffne als Administrator **Administration > Tools > Einstellungen > Freigabeverhalten**.
2. Wähle einen Grundstandard. Bei aktiver Modelltrennung gibt es getrennte Auswahlen für **Privat** und **Öffentlich**.
3. Speichere die Änderung.

Ohne Modelltrennung bearbeitest du unter **Alle Modelle** die privaten Werte. Öffentliche Werte bleiben gespeichert. Eigene Aktionsregeln haben Vorrang; ein Wechsel des Grundstandards entfernt sie nicht. Das Info-Symbol am Preset zeigt dessen vollständige Vorgaben.

### Welche Auswahl passt?

| Grundstandard | Normales Lesen | Sensibles Lesen | Schreiben | Löschen |
| --- | --- | --- | --- | --- |
| Alles bestätigen | Nachfragen | Nachfragen | Nachfragen | Nachfragen |
| Ausgewogen | Nachfragen | Nachfragen | Nachfragen | Nachfragen |
| Komfortabel | Automatisch | Automatisch | Nachfragen | Nachfragen |
| Automatisch außer Löschen | Automatisch | Automatisch | Automatisch | Nachfragen |
| Vollautomatisch | Automatisch | Automatisch | Automatisch | Automatisch |

**Komfortabel** ist die Vorgabe für private, **Ausgewogen** für öffentliche Modelle. Beide erlauben öffentliche Recherche, Sessions lesen und durchsuchen, Memories lesen, Session-Dateien lesen und bearbeiten, Dateien bereitstellen, Medien erzeugen/verarbeiten, Skills laden, aktuelle Tool-Ergebnisse nachlesen und **Computer anzeigen** automatisch. Diese Ausnahmen gelten auch in den großzügigeren Presets, nicht bei **Alles bestätigen**. **Computer übernehmen** bleibt eine separate Schreibaktion. Die Sichtbarkeit deiner Memories bleibt dabei unverändert. Zugriffe öffentlicher Modelle auf andere private Sessions bleiben sensibles Lesen und folgen der entsprechenden Preset-Spalte. Zusätzlich erforderliche Quell-, Ziel- und Verbindungsrechte bleiben bestehen.

**Variablen und Secrets verwenden** verlangt standardmäßig eine Freigabe. Für Secrets kannst du den [automatischen Zugriff pro Eintrag](variablen-und-secrets.md#gespeicherte-werte-verwalten) einstellen. Für die [Weitergabe geschützter Tool-Ergebnisse an andere Integrationen](integrationen.md#tool-ergebnisse-weiterverwenden) gilt in allen Vorgaben zunächst **Nachfragen**. Für Browser gelten [gesonderte Vorgaben](browser.md#rechte-und-risiken).

!!! warning "Automatisch ist keine Sicherheitsgarantie"
    Deaktivierte Fähigkeiten, Eigentümergrenzen und technische Sperren gelten weiter. Ein erlaubter Shell-Befehl oder Website-Klick kann trotzdem löschen, obwohl das Preset Löschaktionen bestätigen lässt. Die Kategorien erkennen nicht jede Wirkung beliebiger Programme oder Webseiten. Sensible Inhalte werden ebenfalls nicht vollständig erkannt.

## Mitgelieferte Agenten anpassen oder zurücksetzen

Mit Adminrechten kannst du **Allgemein**, **Plan**, **Build**, **Interactive** und **Sysadmin** unter **Administration > Agenten > Agentenprofile** bearbeiten, aber nicht umbenennen oder löschen.

1. Öffne das Profil und ändere im Reiter **Profil** zum Beispiel die Anweisungen oder die maximale Anzahl an Tool-Aufrufen.
2. Wähle **Speichern**. Die Änderungen gelten für die gesamte Instanz. Abgeleitete Profile übernehmen sie nur für geerbte Werte. Die Übersicht markiert das Profil als **Angepasst**. Unveränderte Felder erhalten bei Updates weiterhin die mitgelieferten Vorgaben.

Mit **Auf Werkseinstellungen zurücksetzen** stellst du die Vorgaben der installierten Version wieder her. Nach der Bestätigung gehen auch ungespeicherte Eingaben in diesem Reiter verloren. Prüfe danach bei Bedarf die Schreibregeln für die Session-Ablage und den temporären Arbeitsordner. Separat verwaltete Tool-Rechte, Integrationen, Modell, Persona und der Aktivierungsstatus bleiben unverändert.

## Rechte eines Agentenprofils anpassen

Mit Adminrechten kannst du die Zugriffsrechte unter **Administration > Tools** anpassen. Für eigene Profile unter **Einstellungen > Tools** brauchst du beide [Gruppenrechte](betrieb-und-datensicherung.md#zugriffe-uber-gruppen-steuern): **Eigene Agentenprofile verwalten** und **Tool-Regeln anpassen**. Ohne das zweite Recht kannst du eigene Profile weiterhin verwenden, aber deine persönlichen Tool-Regeln wirken nicht.

| Profil | Dateiaktionen im Arbeitsordner | Erkannte Shell-Aktionen |
| --- | --- | --- |
| Plan | Lesen automatisch; Schreiben/Löschen nachfragen | Lesen automatisch; Schreiben/Löschen nachfragen |
| Build | Lesen, Schreiben und Löschen automatisch | Lesen, Schreiben und Löschen automatisch |
| Interactive | Lesen, Schreiben und Löschen automatisch | Lesen, Schreiben und Löschen automatisch |
| Sysadmin | Lesen automatisch; Schreiben/Löschen nachfragen | Lesen automatisch; Schreiben/Löschen nachfragen |

Diese Profilregeln können vom Grundstandard abweichen. Plan, Build und Interactive fragen bei Dateiaktionen außerhalb des Arbeitsordners zusätzlich nach; Sysadmin erlaubt diesen Bereich standardmäßig. Shell ist nicht auf den Arbeitsordner beschränkt. Automatische Lesezugriffe gelten bei diesen Profilen auch für öffentliche Modelle; gelesene Inhalte können an den Provider übertragen werden.

**Plan implementiert nicht**, auch wenn eine Tool-Freigabe vorliegt. Wechsle für eine gewünschte Umsetzung zu Build oder Interactive und beauftrage sie ausdrücklich.

**Interactive** verbindet Besprechung und Umsetzung ohne Profilwechsel: Es analysiert standardmäßig und setzt erst einen ausdrücklichen Auftrag wie „Setz das um“ um, einschließlich passender Prüfungen. Ein „Passt“ zu einem Vorschlag genügt nicht. Danach kehrt es zur Analyse zurück. Das ist eine Prompt-Regel, **keine technische Schreibsperre**; die Datei- und Shell-Rechte entsprechen Build. Wähle Interactive in einer Session mit der aktuellen Coding-Vorlage. Bestehende Sessions behalten ihre Agentenauswahl; erneutes Auswählen der Coding-Vorlage übernimmt auch deren Modell-, Reasoning- und Memory-Vorgaben.

### Aufgaben mit Build übergeben

Für deinen Auftrag darf **Build** eine passende bestehende oder neue Session wählen. Projekte legt Build nur auf ausdrücklichen Wunsch an. Mit den Standardvorgaben braucht es dafür keine zusätzliche Bestätigung. Das gilt auch beim Lesen, Erstellen, Aktivieren, Ändern und manuellen Starten von Automationen. Vor dem Löschen fragt Build nach. Mit **Alles bestätigen** oder eigenen Aktionsregeln kannst du diese Vorgaben ändern.

Prüfe bei einer Rückfrage das Ziel und den Auftrag. Ein Start mit anderen Rechten, etwa mit zusätzlichen Freigaben oder Zugangsdaten der Ziel-Session, braucht eine einmalige Bestätigung. Das gilt auch für Änderungen und Starts von Automationen in anderen Sessions oder mit einem anderen Ausführungsmodell.

**Private Übergaben an öffentliche Ziele freigeben** steht unabhängig vom Lesen privater Sessions auf **Nachfragen**. Stellst du dieses Zusatzrecht auf **Automatisch**, kann Build den Übergabetext ohne gesonderte Rückfrage an eine öffentliche Session oder ein öffentliches Modell senden. Der Verlauf, Dateien und Freigaben der ursprünglichen Session werden nicht übertragen.

### Eine eigene Aktionsregel speichern

1. Wähle das Profil und öffne **Berechtigungen**.
2. Wähle **Eigene Regel hinzufügen**, dann **Tool oder Bereich** und die Aktion. Gruppenweite Zusatzrechte findest du unter **Zusatzrechte**.
3. Wähle gegebenenfalls den Modellbereich und **Automatisch**, **Nachfragen** oder **Deaktiviert**. Mit **Alle Modelle** legst du dieselbe Berechtigung für private und öffentliche Modelle an, sofern für die Aktion noch keine eigene Regel in einem der beiden Bereiche existiert.
4. Wähle **Übernehmen**, anschließend **Speichern** auf der Seite.

Die Liste zeigt eigene Regeln. Entfernen stellt die Vererbung wieder her, getrennt je Modellbereich. Gemeinsam verwendete Aktionen ändern dieselbe Regel bei allen betroffenen Tools. **Alle eigenen Regeln entfernen** entfernt die Aktionsregeln des Formulars, nicht die Tool-Einstellungen; erst Speichern übernimmt dies dauerhaft.

Mindestens ein globales Profil muss aktiv bleiben; Sessions mit deaktiviertem Profil bleiben lesbar.

## Tools ein- oder ausschalten

Unter **Tool-Einstellungen > Globaler Standard** sehen Administratoren die Tools und deren technische Einstellungen. Ausschalten erhält die Werte und Aktionsregeln. Ein Profil zeigt stattdessen nur eigene Abweichungen; **Eigene Einstellung hinzufügen** ergänzt Tool-Verfügbarkeit oder Shell-Präfixe. Entfernen stellt die Vererbung wieder her.

Ein Profil kann kein global deaktiviertes Tool einschalten. Einschalten gewährt außerdem keine zusätzlichen Aktionsrechte. Änderungen wirken beim nächsten Aktualisieren des Toolangebots; bereits angebotene oder gestartete Aufrufe einer laufenden Modellrunde können noch ausgeführt werden. Abbruch macht abgeschlossene externe Wirkungen nicht rückgängig.

## Vertrauliche Pfade schützen

Unter **Dateisystem > Vertrauliche Pfade und mögliche Secret-Ausgabe** steuerst du den zusätzlichen Schutz erkannter vertraulicher Computerpfade und möglicher Secret-Ausgaben der Shell:

- **Nachfragen** verlangt Zustimmung für die konkrete Aktion.
- **Deaktiviert** blockiert den Zugriff.
- **Automatisch** entfernt nur diese zusätzliche Nachfrage.

Normale Aktionsrechte und Computergrenzen gelten weiterhin. Die Erkennung ist unvollständig; speichere Geheimnisse nicht in ungeschützten Prompts oder temporären Arbeitsdateien.

## Shell-Präfixe konfigurieren

Unter **Tool-Einstellungen > Globaler Standard** öffnest du beim Shell-Tool **Shell-Präfixe konfigurieren**. Eigene Profile verwenden **Eigene Einstellung hinzufügen**. Trage getrennt für Lesen und Schreiben ein Tokenpräfix pro Zeile ein und speichere die Seite nach **Übernehmen**.

Jeder Teilbefehl muss passen. Ohne eigenen Eintrag wird geerbt; eine ausdrücklich leere Liste verwendet keine Präfixe. Präfixe können eine Aktionsrückfrage ersetzen, aber keine Löschfreigabe, Abschaltung, Computergrenze oder gesonderte Freigabe vertraulicher Daten. Zum tatsächlichen [Geltungsbereich von Shell-Freigaben](freigaben-und-datenfreigabe.md#shell-aktionen) siehe die Freigabeanleitung.

## Integrationsrechte

Rechte und Ressourcen einer Integration bearbeitest du an der [jeweiligen Verbindung](integrationen.md#rechte-und-profilverfugbarkeit), nicht in den globalen Tool-Regeln. Modellwahl gehört zu [Standardmodellen und Sessionvorlagen](provider-und-modelle.md#standardmodelle-und-sessionvorlagen), Arbeitsanweisungen zum Agentenprofil.

## Lokale Funktionen

Einrichtung und Bedienung stehen jetzt unter [Computer und Terminal](computer-und-terminal.md), [Git und Worktrees](git-und-worktrees.md) sowie [Browser verwenden](browser.md). Die Grenzen für Datei- und Shell-Aktionen erklärt [Freigaben und Datenfreigabe](freigaben-und-datenfreigabe.md).
