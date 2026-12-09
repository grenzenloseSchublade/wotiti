---
description: "WoTiTi Dokumentation – Funktionsreferenz, Bedienungsanleitung und Konfiguration."
---

# Dokumentation

Vollständige Referenz zu allen Funktionen, Konfigurationsoptionen und Arbeitsabläufen.

WoTiTi besteht aus zwei Komponenten: der **Erfassungs-App** (Timer) und dem **Analytics-Dashboard**. Diese Seite beschreibt beide.

---

## Erfassungskomponente (Work Time Timer)

### Start, Pause, Stop

Die drei operativen Zustände:

- **▶ Start** – Arbeitssitzung beginnt, Timer läuft
- **▮▮ Pause** – Unterbrechung: die Sitzung wird beendet, die Pause separat erfasst (zählt nicht als Arbeitszeit). **▶ Weiter** (bzw. `Strg+S`) startet eine neue Sitzung auf demselben Projekt.
- **■ Stop** – Sitzung wird beendet und in der Datenbank gespeichert

Gespeichert werden Start- und Stop-Ereignisse je Benutzer und Projekt; Sitzungen und Dauern ergeben sich daraus, Pausen stehen in einer eigenen Tabelle.

### Benutzer und Projekte

- **Auswahllisten statt Freitext**: Benutzer und Projekt werden aus einer Liste gewählt (kein Eintippen). Ein Buchstabe springt zum nächsten Eintrag mit diesem Anfangsbuchstaben (mehrfach drücken = weiter).
- **Neues Projekt**: Knopf **Neu...** neben dem Projektfeld, Rechtsklick aufs Projektfeld oder **Datei → Neues Projekt...**. **Neuer Benutzer**: Rechtsklick aufs Benutzerfeld oder **Datei → Neuer Benutzer...**. Erlaubt sind Buchstaben, Ziffern, Leerzeichen, `_` und `-`; ein Name, der sich nur in Groß-/Kleinschreibung von einem vorhandenen unterscheidet, wird abgelehnt. Passt der Name zu einem ausgeblendeten Eintrag, bietet WoTITI an, ihn wieder einzublenden.
- Projekte sind benutzerübergreifend (geteilt)
- **Projekt wechseln während eine Session läuft**: einfach ein anderes Projekt im Dropdown wählen — die laufende Session wird gestoppt und für das neue Projekt sofort eine neue gestartet. Wechselt man innerhalb von 2 Minuten nach dem Start, wird die eben gestartete Session einfach umgehängt (kein Mini-Eintrag).
- **Rechtsklick auf das Projektfeld**: Neues Projekt, **Umbenennen** (alle Zeiten, Pausen und Notizen wandern mit; ein bereits existierender Name führt beide Projekte zusammen) und **Ausblenden** (mit „Rückgängig" in der Statusleiste). Umbenennen gibt es auch unter **Extras → Projekt umbenennen...**.

### Zeiten nachtragen und korrigieren

- **„+ Eintrag"** (neben dem Projektfeld, `Strg+Umschalt+N`, Menü **Sitzung → Zeit nachtragen...** oder Rechtsklick in die Liste) öffnet den Nachtragen-Dialog. Start ist mit dem Ende des letzten Eintrags des Tages vorbelegt, die Notiz des Projekt-Tages lässt sich direkt mit erfassen.
- Zeitfelder sind tolerant: `930`, `9.30`, `9:30`, `9h30`, `17` sind Uhrzeiten; ins Startfeld darf eine Spanne (`9-12:30`), ins Ende-Feld eine Dauer (`1h30`, `90m`, `+1:30`). Unter den Feldern zeigt eine Vorschau sofort, wie die Eingabe verstanden wird.
- Datumsfelder verstehen `26.05.2026`, `26-05-2026` und kurz `26.5.`.
- **Laufende Session korrigieren** (Menü **Sitzung** oder Rechtsklick auf die laufende Zeile): Startzeit per `-15`/`-5`/`+5` oder „an letzten Eintrag" anpassen, oder mit **Stoppen um** einen vergessenen Stopp rückwirkend setzen.
- **Rechtsklick auf eine Session**: Bearbeiten, **Weiter** (dasselbe Projekt jetzt neu starten), Übertragen-Häkchen, Zeit nachtragen, **Löschen**. Gelöscht wird ohne Rückfrage — die Statusleiste bietet „Rückgängig" an (`Strg+Z`).
- Überschneidet sich eine Zeit mit einer anderen Session (projektübergreifend), weist ein Dialog darauf hin; speichern bleibt möglich.

### Pomodoro

Konfigurierbare Fokus-Intervalle:

| Parameter | Standard |
|-----------|----------|
| Arbeitsblock | 25 min |
| Kurze Pause | 5 min |
| Sessions bis lange Pause | 4 |
| Lange Pause | 15 min |

Standardmäßig aus; einschalten und anpassen unter Einstellungen › Pomodoro. Nach jedem Arbeitsblock startet die Pause automatisch (optional mit Ton) und wird separat erfasst (`break_events`). Anders als die manuelle Pause zählt eine Pomodoro-Pause als Arbeitszeit. Mit „Nach Pause automatisch fortsetzen" läuft danach der nächste Block, sonst geht es mit **Start** weiter.

### Mini-Modus

Kompakte Always-on-Top-Ansicht (`Strg+M`, Knopf **▽ Mini**):

- Schwebt über anderen Fenstern, frei verschiebbar
- Zeigt Timer, Projektauswahl und Start/Pause/Stop; **△** führt zurück zum Hauptfenster
- Fensterposition wird gespeichert und beim Öffnen in den sichtbaren Bildschirmbereich eingepasst

### Timer-Kachel

- Untertitel: Status · Projekt. Wird ein anderer Tag angezeigt, steht dort das Datum statt „Leerlauf".
- Zweite Zeile: **Tag 3:20 h · KW 22:46 h** — alle Projekte des angezeigten Tages bzw. seiner Kalenderwoche, inkl. laufender Sitzung. Die Gesamtzeit des Projekts steht im Tooltip.

### Wochenansicht und Monatsübersicht

**Woche ›** (in der Timer-Kachel) bzw. **Ansicht → Wochenansicht / Monatsübersicht** blendet statt der Tagesliste eine Übersicht ein; **‹ Tag** schaltet zurück. Oben rechts wechselt **Woche | Monat**.

Woche (ISO-KW, Mo–So):

- Balkendiagramm der Tagesarbeitszeiten mit stabilen Projektfarben; Wochenenden grau, Feiertage rot (Land/Region in den Einstellungen)
- ‹ › blättert wochenweise und nimmt das Datumsfeld mit (gleicher Wochentag, höchstens heute); Klick auf den Titel springt zur aktuellen Woche
- **Klick auf einen Tag** öffnet die Übertragen-Ansicht für diesen Tag; ✓ zeigt „übertragen"
- **Klick auf ein Projekt in der Legende** filtert die Woche auf dieses Projekt (Titel „KW 25 · Projekt"), erneuter Klick zeigt wieder alle
- **✓ Woche** hakt alle sichtbaren Einträge der Woche als übertragen ab
- Unten: **Σ · Soll · Saldo**. Soll laut „Sollzeit Mo–So" (Feiertage = 0, Urlaub/Krank abgezogen). Der heutige Tag geht erst nach Ende des Erinnerungs-Zeitfensters (Standard 18:00) oder bei erreichtem Tagessoll in den Saldo ein — vorher trägt er 0 bei, der Saldo ist also tagsüber weder künstlich im Minus noch im Plus
- Die laufende Sitzung zählt mit

Monat (Kalender, eine Zeile je KW):

- Jede Zelle: Tagessumme, ✓ wenn alles übertragen, **Urlaub / Krank / Frei** bei eingetragener Abwesenheit, rot **fehlt** für vergangene Arbeitstage ohne Eintrag und ohne Abwesenheit (nicht bei Feiertagen)
- Rechte Spalte: Summe und Saldo der KW (nur Tage dieses Monats); Klick darauf öffnet die Woche
- Klick auf einen Tag öffnet die Übertragen-Ansicht
- Unten: **Monat: Ist · Soll · Saldo**, optional **Gleitzeit** (laufender Saldo seit Stichtag), Urlaubs-/Krankheitstage des Monats, Projektsummen und Anzahl offener Übertragungen
- Klick auf ein Projekt filtert auch den Monat (Soll/Saldo/Gleitzeit dann ausgeblendet)
- **Gleitzeit** einrichten unter Einstellungen › Erfassung: „Gleitzeit ab" (Datum) und „Anfangssaldo (h)", z. B. `-2,5` oder `7:30`. Leer = aus. Gerechnet wird tageweise (Ist − Soll), daher ohne Fehler an Monatsgrenzen.

### Abwesenheiten (Urlaub, Krank, Frei)

Ein Arbeitstag ohne Eintrag gilt als **vergessen** und erscheint im Monat als „fehlt". Abwesenheiten werden deshalb ausdrücklich eingetragen: **Rechtsklick auf einen Tag** in Wochen- oder Monatsansicht bzw. in der Tagesliste → „Abwesenheit eintragen..." oder **Sitzung → Abwesenheit eintragen...**.

- **Art**: Urlaub, Krank, Frei (Gleitzeittag); **Von–Bis** für mehrere Tage (Wochenenden und Feiertage werden übersprungen), **halber Tag** bei einem einzelnen Tag, optional eine Notiz
- **Urlaub und Krank** senken das Soll des Tages (halber Tag = halbes Soll) — der Saldo bleibt unberührt
- **Frei (Gleitzeittag)** lässt das Soll stehen: der Tag baut Gleitzeit ab, gilt aber nicht als „fehlt"
- Ein bereits belegter Tag öffnet den Dialog vorbelegt mit **Entfernen**; `Strg+Z` nimmt das letzte Eintragen zurück
- An ganztägigen Abwesenheitstagen gibt es keine „Kein Timer"-Erinnerung; die Wochenprognose rechnet geplante Abwesenheiten ein

### Übertragen ins Firmensystem (Strg+U)

Die Übertragen-Ansicht zeigt **einen Tag, eine Zeile je Projekt** — so, wie die Zeiten abgetippt werden: Projekt · Zeit · Buchungstext. Mit ‹ › wird der Tag gewechselt.

- **Rundung** (Einstellungen › Übertragen & KI): auf 5/6/10/15/30 min, kaufmännisch oder aufrunden. Gerundet wird **nur die Projekt-Tagessumme und nur in dieser Ansicht** — gespeichert bleibt minutengenau. Ein Tooltip auf der Zeit zeigt den ungerundeten Wert.
- **Kopieren** legt die Zeile Tab-getrennt in die Zwischenablage (passt in Tabellen und viele Webformulare); **Tag kopieren** (Strg+C) alle Zeilen. Zeitformat `1:30` oder `1,50` einstellbar.
- Der Haken **übertragen** speichert sofort; **Alle übertragen** hakt den Tag ab.
- Ist der KI-Assistent aktiv, formuliert **KI...** die Stichpunkte zu einem Buchungstext.

### KI-Assistent (optional)

Aus Stichpunkten („Login-Bug; Review PR 42") wird ein knapper, sachlicher Buchungstext. Einschalten unter Einstellungen › Übertragen & KI.

- **Anbieter** (Adresse und Modell werden passend vorbelegt, das Modellfeld bietet Vorschläge und erlaubt eigene Namen):
  - **Anthropic (Claude)** — Standard `claude-haiku-5-5` (günstig, schnell); größer: `claude-sonnet-5-5`, `claude-opus-5-5`
  - **OpenAI (GPT)** — Standard `gpt-6-luna`; größer: `gpt-6.2-sol`
  - **Andere (OpenAI-kompatibel)** — eigene Adresse, z. B. Mistral `https://api.mistral.ai/v1`, Google Gemini `https://generativelanguage.googleapis.com/v1beta/openai`, OpenRouter `https://openrouter.ai/api/v1`. Azure OpenAI wird nicht unterstützt.
  - **Lokal (Ollama / LM Studio)** — `http://localhost:11434/v1` bzw. `http://localhost:1234/v1`, ohne Schlüssel, Daten bleiben auf dem Rechner
- **Was gesendet wird**: nur Stichpunkte und Projektname (Dauer optional). Keine Namen, keine Uhrzeiten. Der Dialog zeigt den exakten Text **vor** dem Senden; nichts geht ohne Klick auf „Senden" raus.
- **Ergebnis**: bearbeitbar, dann „Als Notiz übernehmen" (Strg+Z stellt die Stichpunkte wieder her) oder „Kopieren".
- **API-Schlüssel**: Unter Windows verschlüsselt WoTITI ihn mit DPAPI, gebunden an das Windows-Benutzerkonto — eine kopierte `config.json` ist auf einem anderen Konto/Rechner wertlos (auf anderen Systemen wird er nur kodiert, dort besser die Umgebungsvariable nutzen). Alternativ Umgebungsvariable `WOTITI_AI_KEY` (immer) bzw. `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` für den jeweiligen Anbieter (hat Vorrang). Der Schlüssel steht nie im Programm/der EXE.
- Erreichbar auch über Extras › „Buchungstext formulieren (KI)..." und den Rechtsklick in der Tagesliste.

### Wochenprognose

**Extras → Wochenprognose...** schätzt die aktuelle und die nächste Woche:

- Prognose je Wochentag = **Median der letzten 8 abgeschlossenen Wochen**. Feiertage und eingetragene Abwesenheiten zählen nicht mit; Arbeitstage ohne Eintrag (vergessen) ebenfalls nicht — ihre Anzahl steht im Hinweis. Bei weniger als 3 Werten gilt die Sollzeit („zu wenig Daten"). Eingetragene künftige Abwesenheiten senken Prognose und Soll.
- Je Tag: Ist (vergangene Tage der laufenden Woche), Prognose, Soll; darunter die erwarteten Stunden der wichtigsten Projekte.
- Unten: **Ist bisher · erwartet · Soll · Saldo erwartet** für die Woche.
- **Wochenplan (KI)...** (nur mit aktivem KI-Assistenten) schlägt einen kurzen Wochenplan vor. Gesendet werden nur aggregierte Stunden je Projekt und Soll; die Stichpunkte der letzten 2 Wochen nur, wenn das Häkchen gesetzt ist (Standard: aus). Vorschau vor dem Senden, Ergebnis nur zum Kopieren.

### Erinnerungen und Hinweise

- **Kein Timer läuft**: im eingestellten Zeitfenster (Standard 08:00–18:00) an Tagen mit Sollzeit, wenn seit 10 min kein Timer lief, der Nutzer am Rechner aktiv ist und das Tagessoll noch nicht erreicht ist — höchstens alle 30 min. Hinweis in der Statusleiste, unter Windows blinkt zusätzlich die Taskleiste.
- **Offene Übertragungen**: nach Ende des Zeitfensters einmal täglich (freitags für die ganze Woche), nur wenn etwas offen ist und kein Timer läuft.
- **Arbeitstage ohne Eintrag**: einmal täglich prüft WoTITI die laufende und die vorige Woche bis gestern. Ein Arbeitstag ohne Zeit und ohne Abwesenheit wird gemeldet („Kein Eintrag am Mi 09.12. - wohl vergessen?"); liegt er mitten in der Woche (davor und danach gearbeitet), heißt es „wohl vergessen", am Wochenrand „vergessen oder abwesend?". Der Link **Ansehen** bzw. **Im Monat zeigen** springt zum Tag; dort Zeit nachtragen oder per Rechtsklick eine Abwesenheit eintragen. Tage vor dem allerersten Eintrag zählen nicht.
- **Arbeitszeitgesetz** (passiv): die Tagesliste markiert Tage mit mehr als 10 h, zu wenig Pause (30/45 min ab 6/9 h; nur Lücken ≥ 15 min zählen) oder weniger als 11 h Ruhezeit zum Vortag. Nur Hinweis, keine Rechtsberatung; Grenzen in `config.json` (`arbzg_max_daily_hours`, `arbzg_rest_hours`).

### Tagesnotizen und Übertragen-Status

Pro Benutzer, Projekt und Tag kann eine **Notiz** (max. 44 Wörter) erfasst werden – als Gedächtnisstütze für den manuellen Übertrag der Zeiten in ein Firmensystem. Das Notizfeld wächst mit dem Inhalt (bis zur Einstellung „Notizfeld max. Zeilen"); ab 35 Wörtern erscheint ein Wortzähler, über 44 Wörter wird er rot und die Kürzung beim Speichern in der Statusleiste gemeldet. `Enter` speichert, `Esc` verwirft die Änderung, `Shift+Enter` fügt einen Zeilenumbruch ein. **Rechtsklick** bietet Kopieren/Einfügen und **frühere Notizen** desselben Projekts zum Übernehmen. Ist der Übertrag erledigt, markiert die Checkbox **„übertragen"** den Projekt-Tag (mit Zeitstempel); der Status erscheint als `✓ übertragen` in der Ereignisliste, in der Wochen- und Monatsansicht. Tageweise abhaken geht in der Übertragen-Ansicht (Klick auf den Tag), wochenweise mit **✓ Woche**.

### Tastenkürzel

| Kombination | Funktion |
|-------------|----------|
| `Strg+S` | Start |
| `Strg+E` | Stop |
| `Strg+P` | Pause (weiter mit `Strg+S`) |
| `Strg+M` | Mini-Modus an/aus |
| `Strg+←` / `Strg+→` | Tag zurück / vor |
| `Strg+T` | Heute |
| `Strg+N` | Notizfeld fokussieren |
| `Strg+G` | Übertragen-Häkchen setzen/entfernen |
| `Strg+Umschalt+N` | Zeit nachtragen |
| `Strg+Z` | Letzte Löschung/Umbenennung/KI-Übernahme rückgängig |
| `Strg+U` | Übertragen-Ansicht |
| `Strg+1` … `Strg+9` | Projekt Nr. 1–9 der Liste wählen (bei laufendem Timer: Projektwechsel) |
| `F5` | Anzeige neu laden |

Die Kürzel wirken, solange ein WoTITI-Fenster den Fokus hat (auch im Mini-Modus) — es sind keine systemweiten Hotkeys. Steht der Cursor in einem Textfeld (z. B. Notiz), gehören die Tasten dem Feld; nur `F5` wirkt immer. Die meisten Kürzel stehen auch in den Menüs **Sitzung** und **Ansicht**.

### Farbschema des Dashboards

Die Erfassungs-App hat bewusst den klassischen Windows-95-Look. Für das Dashboard gibt es zwei dunkle Farbschemata, wählbar unter Einstellungen › Anzeige › „Farbschema (nach Neustart)":

- **Modern** (Standard) – Cyan/Pink-Akzente
- **Synthwave** – Neon-Retro-Farben

### Menüleiste und Verwaltung

Selten genutzte Aktionen liegen in der Menüleiste: **Datei** (Neues Projekt, Neuer Benutzer, Datenbank laden, Beenden), **Sitzung** (Start, Pause, Stop, Zeit nachtragen, Laufende Sitzung korrigieren, Übertragen, Abwesenheit eintragen, Rückgängig), **Ansicht** (Wochenansicht, Monatsübersicht, Tagesliste, Tag zurück/vor, Heute, Mini-Modus, Neu laden), **Extras** (Auswertung (Dashboard), Projekt umbenennen, Buchungstext (KI), Wochenprognose, Einstellungen), **Hilfe** (Über). Die großen Knöpfe sind nur Start/Pause/Stop/Mini.

In **Einstellungen › Daten › Verwaltung** lassen sich Benutzer und Projekte **ausblenden (archivieren)** und wieder einblenden: Archivierte Einträge verschwinden aus den Auswahl-Listen, ihre Daten (Zeiten, Notizen, Statistik) bleiben vollständig erhalten. Neue Benutzer/Projekte entstehen über **Neu...**, den Rechtsklick auf die Felder oder das Datei-Menü.

Bei **Rechner-Standby** (z. B. übers Wochenende) wird eine laufende Session automatisch beendet — der Stop wird auf den Zeitpunkt vor dem Standby **rückdatiert**, ebenso beim Inaktivitäts-Auto-Stop (konfigurierbare Schwelle, Standard 60 min; kurze Pausen zählen weiter als Arbeitszeit).

### Einstellungen

Erreichbar über Extras › Einstellungen. Fünf Reiter:

| Reiter | Inhalt | Standard |
|--------|--------|----------|
| **Erfassung** | Standard-Benutzer, Standard-Projekt, Auto-Stop nach Inaktivität, Sollzeit Mo–So, Gleitzeit ab + Anfangssaldo, Erinnerungen (kein Timer, offene Übertragungen, Tage ohne Eintrag), ArbZG-Hinweise, „Mit Windows starten" | Windows-Anmeldename · zuletzt genutztes Projekt · 60 min · 8 h Mo–Fr · Erinnerungen und Hinweise an |
| **Anzeige** | Einträge chronologisch, Notizfeld max. Zeilen, Feiertags-Land/Bundesland, „Durchschnitte nur über Arbeitstage" (+ „Feiertage ebenfalls ausnehmen"), Dashboard-Port und -Farbschema | gruppiert · 4 · DE/NW · an · 8052 · Modern |
| **Pomodoro** | Aktiv, Längen, „Lange Pause alle N Pomodoros", Auto-Fortsetzen, Sound (ausgegraut, solange Pomodoro aus ist) | aus |
| **Übertragen & KI** | Rundung + Modus, Zeitformat, KI-Assistent (Anbieter, Modell, Adresse, Schlüssel, „Verbindung testen") | keine Rundung · 1:30 · KI aus |
| **Daten** | Datenbank laden/neu/löschen, Backup-Ordner + Aufbewahrung + „Öffnen", Benutzer/Projekte ausblenden, Logdatei (`wotiti.log`) | `<DB-Ordner>/backups` · 7 Tage |

### Datenspeicherung

- **Ort**: Ordner `data\` neben `wotiti.exe` (bei Start aus dem Quellcode: `data/` im Projektordner) — darin `app_database.db` (SQLite), `config.json` und `wotiti.log`
- **Tabellen**: `users`, `projects`, `events` (Start-/Stop-Ereignisse), `break_events` (Pausen), `daily_notes` (Notizen/übertragen), `absences` (Abwesenheiten), dazu interne Tabellen
- **Backup**: automatisch einmal täglich beim Start (Ordner und Aufbewahrung unter Einstellungen › Daten; z. B. Netzlaufwerk/OneDrive); manuell: `.db`-Datei bei geschlossener App kopieren (die Datenbank läuft im WAL-Modus, offene Änderungen stehen sonst noch in der `-wal`-Datei). In einem eigenen Backup-Ordner tragen die Dateien eine Kennung von Rechner und Datenbank — teilen sich mehrere Installationen einen Ordner, löscht keine die Backups der anderen. Die Datenbank ist nicht verschlüsselt; für sensible Daten wird Festplattenverschlüsselung empfohlen (BitLocker, LUKS).

### Session-Schutz

Bei aktivem Timer wird beim Schließen eine Bestätigung angefordert. **Windows-Abmelden/Herunterfahren** beendet eine laufende Session sauber (bei längerer Inaktivität rückdatiert auf deren Beginn). Bricht die App doch einmal hart ab, schließt der nächste Start die offene Session zum letzten Lebenszeichen (Heartbeat, etwa minütlich).

Sitzungen über Mitternacht werden in der Tagesliste auf beide Tage aufgeteilt („bis Folgetag" / „ab Vortag"); Tagessummen, Wochen-, Monats- und Übertragen-Ansicht rechnen identisch. Dauern rechnen die Zeitumstellung korrekt ein (01:30–03:30 = 1 h im März, 3 h im Oktober).

---

## Analysekomponente (Work Time Insights)

Interaktives Dashboard im Browser, geöffnet über **Extras → Auswertung (Dashboard)**. Es startet erst beim ersten Aufruf (das dauert einige Sekunden) und läuft dann bis zum Beenden von WoTITI unter `http://127.0.0.1:8052` (Port unter Einstellungen › Anzeige; ist er belegt, nimmt WoTITI den nächsten freien).

### Tab 1: KW-Report

Die **Kalenderwochen-Matrix** Projekt × Mo–So in **H:MM** — exakt die Werte für den manuellen Übertrag ins Firmensystem. Mit KW-Navigation (‹ ›), Zeilen-/Spaltensummen, ✓ an bereits übertragenen Tagen (Tooltip zeigt Übertragungsdatum), ° markiert Tagesnotizen (Volltext im Tooltip) und einem Hinweis-Badge für offene (nicht übertragene) Tage.

### Tab 2: Übersicht

Eckdaten der geladenen Datenbasis: Gesamtstunden, Zeitraum, Arbeitstage, Sessions, Projekte/Benutzer, Datenqualitäts-Badges (offene Sessions, Wochenend-/Feiertags-Einträge). Datums- und Projektfilter wirken hier, der Wochenend-Schalter bewusst nicht.

### Tab 3: Grundlagen

Stunden pro Projekt (Kreisdiagramm), Gesamtstunden und Ø Stunden pro Tag. Bei nur einem Benutzer werden die Vergleichs-Controls automatisch ausgeblendet.

### Tab 4: Projekte & Muster

Projektzeit-Statistiken, Tägliche Projektstunden (eine Linie je Projekt), Projektwechsel, Ø Startzeit pro Projekt, Startzeit- und Session-Dauer-Verteilung, Projekt-Unterschiede (explorativ).

### Tab 5: Zeitreihen

Wöchentliche Durchschnittsstunden (Schlüssel `JJJJ-KWnn`, jahresübergreifend eindeutig), Wochentags-Muster (Ø je gearbeitetem Tag, mit Stichproben-Anzahl im Hover), Aktivitäts-Heatmap, Arbeit vs. Pause.

Alle Zeiten erscheinen in Tooltips/Beschriftungen als **H:MM** — identisch zur App. Globale Filter: Datumsbereich (mit Schnellwahl „Diese Woche / Letzte Woche / Alles"), Projekte, Wochenend-Schalter (Startzustand aus der Config, danach gewinnt der Schalter). **Export CSV** lädt die gefilterten Arbeitszeiten als `wotiti_export.csv` herunter.

---

## Datenfluss

```
┌─────────────────────┐
│  Work Time Timer    │ ← Zeiterfassung
└──────────┬──────────┘
           │ speichert
           ↓
   ┌───────────────┐
   │  SQLite DB    │ ← Lokal gespeichert
   │(app_database) │
   └───────┬───────┘
           │
           ↓ liest
   ┌─────────────────────┐
   │ Work Time Insights  │ ← Dashboard
   │  (Dash/Plotly)      │
   └─────────────────────┘
     (http://127.0.0.1:8052)
```

WoTITI arbeitet lokal: keine Telemetrie, keine Cloud-Anbindung. Einzige Ausnahme ist der optionale [KI-Assistent](#ki-assistent-optional) — er sendet nur nach Klick auf „Senden" und nur den angezeigten Text.

---

## Erste Schritte

### 1. Benutzer und Projekt anlegen

Beim ersten Start legt WoTITI einen Benutzer mit dem Windows-Anmeldenamen und ein Projekt „1" an.

1. Eigenes Projekt: Knopf **Neu...** neben dem Projektfeld → Name eingeben → **Anlegen**
2. Projekt „1" bei Bedarf per Rechtsklick aufs Projektfeld umbenennen oder ausblenden
3. Weitere Benutzer: Rechtsklick aufs Benutzerfeld oder **Datei → Neuer Benutzer...**

### 2. Erste Zeiterfassung

1. **Start** (`Strg+S`) → Timer läuft
2. Unterbrechung: **Pause** (`Strg+P`)
3. Weiterarbeiten: **Weiter** (`Strg+S`)
4. Fertig: **Stop** (`Strg+E`) → Session wird gespeichert

### 3. Dashboard nutzen

**Extras → Auswertung (Dashboard)** öffnet das Dashboard im Browser → Tab wählen → Daten analysieren.

---

## Typische Arbeitsabläufe

### Pomodoro-Workflow

Pomodoro zuerst unter Einstellungen › Pomodoro aktivieren.

```
08:00 → Projekt wählen, Start
08:25 → Pause startet automatisch (5 min)
08:30 → nächster Block (automatisch oder mit Start)
08:55 → Stop
```

### Mehrere Projekte am Tag

```
09:00–09:45  "Team-Meeting"     → 45 min
10:00–12:00  "Dokumentation"    → 120 min
13:30–15:00  "Bug-Fixes"        → 90 min
```

Gewechselt wird per Projektauswahl oder `Strg+1` … `Strg+9`: die laufende Session endet, die nächste beginnt sofort. Die Mittagspause (Pause oder Stop) zählt nicht als Arbeitszeit.

---

## Best Practices

**Empfohlen:**

- Täglich Sessions starten – Konsistenz verbessert Datenqualität
- Pausen eintragen – ermöglicht Produktivitätsanalysen
- Projektnamen konsistent halten – „Projekt A" ≠ „Project A"
- Wöchentlich Dashboard reviewen
- Backup-Ordner auf ein anderes Laufwerk legen (Einstellungen › Daten), z. B. Netzlaufwerk/OneDrive

---

## Troubleshooting

### Dashboard zeigt alte oder keine Daten

1. Seite neu laden (`Strg+Umschalt+R`)
2. Dashboard über **Extras → Auswertung (Dashboard)** öffnen — es startet erst beim ersten Aufruf; schlägt der Start fehl, steht der Grund in der Logdatei (Einstellungen › Daten › „Log öffnen"); beim Start aus dem Quellcode braucht das Dashboard `uv sync --extra stats`
3. Den Datumsfilter prüfen („Alles")

### Mini-Modus oder Fenster nicht sichtbar

**△** im Mini-Fenster oder `Strg+M` führt zurück zum Hauptfenster. WoTITI läuft nur einmal: ein erneuter Start holt das laufende Fenster nach vorn.

### Datenexport

Im Dashboard: **Export CSV** (gefilterte Arbeitszeiten). Für den Übertrag ins Firmensystem: Übertragen-Ansicht → **Kopieren** / **Tag kopieren**. Für eigene Auswertungen lässt sich `app_database.db` (bei geschlossener App) auch mit [DB Browser for SQLite](https://sqlitebrowser.org/) öffnen.

---

## Erweiterte Nutzung

### Andere Datenbank verwenden

Einstellungen › Daten › Datenbank: **Durchsuchen...** + **Laden** wechselt zu einer anderen `.db`-Datei, **Neue DB** legt eine leere an (auch über **Datei → Datenbank laden...**). Der Wechsel wirkt sofort; laufende Sessions vorher stoppen.

### Mehrere Instanzen

WoTITI läuft pro Benutzerkonto nur einmal; ein zweiter Start holt das vorhandene Fenster nach vorn. Für getrennte Datenbestände genügt meist der Datenbank-Wechsel (siehe oben).

---

## Weitere Ressourcen

- [Installation](../installation/index.md) – Installationsanleitung
- [Contributing](../contributing-guide.md) – Für Entwickler
- [GitHub Repository](https://github.com/grenzenloseSchublade/wotiti) – Quellcode, Issues, Discussions
