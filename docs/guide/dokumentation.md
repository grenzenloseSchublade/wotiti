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

- **[🟢 START]** – Arbeitssitzung beginnt, Timer läuft
- **[🟡 PAUSE]** – Unterbrechung, Timer pausiert, Session bleibt offen
- **[🔴 STOP]** – Sitzung wird beendet und in der Datenbank gespeichert

Jede Session wird mit Benutzer, Projekt, Startzeit, Dauer und Pausen-Intervallen persistiert.

### Benutzer und Projekte

- **Mehrbenutzer-Support**: Benutzer über „Benutzer verwalten" anlegen, aktiver Benutzer per Dropdown auswählen
- **Projektbasierte Kategorisierung**: Projekt-Dropdown mit Autovervollständigung, neue Projekte on-the-fly erstellbar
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

Pausen werden automatisch vorgeschlagen und separat erfasst (`break_events`-Tabelle). Alle Pomodoro-Parameter sind in den Einstellungen änderbar.

### Mini-Modus

Kompakte Always-on-Top-Ansicht (`Ctrl+M`):

- Schwebt über anderen Fenstern, frei verschiebbar
- Zeigt nur Timer und Start/Stop/Pause
- Fensterposition wird persistent gespeichert

### Wochenansicht (Zeitmaschine)

Die Timer-Kachel lässt sich auf eine scrollbare 7-Tage-Übersicht umschalten:

- Balkendiagramm der Tagesarbeitszeiten mit stabilen Projektfarben
- Navigation durch beliebige Wochen per Pfeilen (‹ ›), der Titel zeigt die Kalenderwoche (KW)
- Wochenenden grau, Feiertage rot markiert (Land/Region konfigurierbar in den Einstellungen)
- Die laufende Sitzung zählt bereits mit (Stand: letzte Aktualisierung)
- **Soll / Saldo** rechts in der Legende: Soll bis heute laut „Sollzeit Mo–So" (Einstellungen › Erfassung, Feiertage = 0), Saldo grün/rot
- **Übertragen...** öffnet die Übertragen-Ansicht

### Übertragen ins Firmensystem (Strg+U)

Die Übertragen-Ansicht zeigt **einen Tag, eine Zeile je Projekt** — so, wie die Zeiten abgetippt werden: Projekt · Zeit · Buchungstext. Mit ‹ › wird der Tag gewechselt.

- **Rundung** (Einstellungen › Übertragen & KI): auf 5/6/10/15/30 min, kaufmännisch oder aufrunden. Gerundet wird **nur die Projekt-Tagessumme und nur in dieser Ansicht** — gespeichert bleibt minutengenau. Ein Tooltip auf der Zeit zeigt den ungerundeten Wert.
- **Kopieren** legt die Zeile Tab-getrennt in die Zwischenablage (passt in Tabellen und viele Webformulare); **Tag kopieren** (Strg+C) alle Zeilen. Zeitformat `1:30` oder `1,50` einstellbar.
- Der Haken **übertragen** speichert sofort; **Alle übertragen** hakt den Tag ab.
- Ist der KI-Assistent aktiv, formuliert **KI...** die Stichpunkte zu einem Buchungstext.

### KI-Assistent (optional)

Aus Stichpunkten („Login-Bug; Review PR 42") wird ein knapper, sachlicher Buchungstext. Einschalten unter Einstellungen › Übertragen & KI.

- **Anbieter**: Anthropic (Claude, Standardmodell `claude-haiku-5-5` — günstig und schnell) oder **OpenAI-kompatibel / lokal** (Ollama `http://localhost:11434/v1`, LM Studio `http://localhost:1234/v1` — ohne Schlüssel, Daten bleiben auf dem Rechner).
- **Was gesendet wird**: nur Stichpunkte und Projektname (Dauer optional). Keine Namen, keine Uhrzeiten. Der Dialog zeigt den exakten Text **vor** dem Senden; nichts geht ohne Klick auf „Senden" raus.
- **Ergebnis**: bearbeitbar, dann „Als Notiz übernehmen" (Strg+Z stellt die Stichpunkte wieder her) oder „Kopieren".
- **API-Schlüssel**: wird nie im Klartext gespeichert. Unter Windows verschlüsselt WoTITI ihn mit DPAPI, gebunden an das Windows-Benutzerkonto — eine kopierte `config.json` ist auf einem anderen Konto/Rechner wertlos. Alternativ Umgebungsvariable `WOTITI_AI_KEY` bzw. `ANTHROPIC_API_KEY` (hat Vorrang). Der Schlüssel steht nie im Programm/der EXE.
- Erreichbar auch über Extras › „Buchungstext formulieren (KI)..." und den Rechtsklick in der Tagesliste.

### Erinnerungen und Hinweise

- **Kein Timer läuft**: im eingestellten Zeitfenster (Standard 08:00–18:00) an Tagen mit Sollzeit, wenn seit 10 min kein Timer lief, der Nutzer am Rechner aktiv ist und das Tagessoll noch nicht erreicht ist — höchstens alle 30 min. Hinweis in der Statusleiste, unter Windows blinkt zusätzlich die Taskleiste.
- **Offene Übertragungen**: nach Ende des Zeitfensters einmal täglich (freitags für die ganze Woche), nur wenn etwas offen ist und kein Timer läuft.
- **Arbeitszeitgesetz** (passiv): die Tagesliste markiert Tage mit mehr als 10 h, zu wenig Pause (30/45 min ab 6/9 h; nur Lücken ≥ 15 min zählen) oder weniger als 11 h Ruhezeit zum Vortag. Nur Hinweis, keine Rechtsberatung; Grenzen in `config.json` (`arbzg_max_daily_hours`, `arbzg_rest_hours`).

### Tagesnotizen und Übertragen-Status

Pro Benutzer, Projekt und Tag kann eine **Notiz** (max. 44 Wörter) erfasst werden – als Gedächtnisstütze für den manuellen Übertrag der Zeiten in ein Firmensystem. Das Notizfeld wächst mit dem Inhalt (bis zur Einstellung „Notizfeld max. Zeilen"); ab 35 Wörtern erscheint ein Wortzähler, über 44 Wörter wird er rot und die Kürzung beim Speichern in der Statusleiste gemeldet. `Enter` speichert, `Esc` verwirft die Änderung, `Shift+Enter` fügt einen Zeilenumbruch ein. **Rechtsklick** bietet Kopieren/Einfügen und **frühere Notizen** desselben Projekts zum Übernehmen. Ist der Übertrag erledigt, markiert die Checkbox **„übertragen"** den Projekt-Tag (mit Zeitstempel); der Status erscheint als `✓ übertragen` in der Ereignisliste und in der Wochenansicht. Dort lassen sich Tage einzeln per Tages-Häkchen oder gesammelt per Wochen-Häkchen abhaken.

### Tastenkürzel

| Kombination | Funktion |
|-------------|----------|
| `Strg+S` | Start |
| `Strg+E` | Stop |
| `Strg+P` | Pause / Resume |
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

Die Shortcuts funktionieren auch wenn das Timer-Fenster im Hintergrund ist.

### Themes

Zwei integrierte Themes, umschaltbar in Einstellungen → Appearance:

- **Modern** (Standard) – helles Interface, Cyan/Pink-Farbschema
- **Synthwave** – dunkler Retro-Look, augenfreundlich für lange Sessions


### Menüleiste und Verwaltung (v2.2.0)

Selten genutzte Aktionen liegen in der Menüleiste: **Datei** (Datenbank laden, Beenden), **Ansicht** (Wochen-/Timer-Ansicht, Mini-Modus, Neu laden F5), **Extras** (Auswertung, Einstellungen), **Hilfe** (Über). Sichtbare Buttons sind nur Start/Pause/Stop/Mini.

In **Einstellungen → Verwaltung** lassen sich Benutzer und Projekte **ausblenden (archivieren)** und wieder einblenden: Archivierte Einträge verschwinden aus den Auswahl-Listen, ihre Daten (Zeiten, Notizen, Statistik) bleiben vollständig erhalten. Neue Benutzer/Projekte werden weiterhin direkt über die Comboboxen im Hauptfenster angelegt.

Bei **Rechner-Standby** (z. B. übers Wochenende) wird eine laufende Session automatisch beendet — der Stop wird auf den Zeitpunkt vor dem Standby **rückdatiert**, ebenso beim Inaktivitäts-Auto-Stop (konfigurierbare Schwelle, Standard 60 min; kurze Pausen zählen weiter als Arbeitszeit).

### Einstellungen

Erreichbar über Extras › Einstellungen. Fünf Reiter:

| Reiter | Inhalt | Standard |
|--------|--------|----------|
| **Erfassung** | Standard-Benutzer, Standard-Projekt, Auto-Stop nach Inaktivität, Sollzeit Mo–So, Erinnerungen, ArbZG-Hinweise, „Mit Windows starten" | Windows-Anmeldename · zuletzt genutztes Projekt · 60 min · 8 h Mo–Fr · an |
| **Anzeige** | Einträge chronologisch, Notizfeld max. Zeilen, Feiertags-Land/Bundesland, „Durchschnitte nur über Arbeitstage" (+ „Feiertage ebenfalls ausnehmen"), Dashboard-Port und -Farbschema | gruppiert · 4 · DE/NW · an · 8052 · Modern |
| **Pomodoro** | Aktiv, Längen, „Lange Pause alle N Pomodoros", Auto-Fortsetzen, Sound (ausgegraut, solange Pomodoro aus ist) | aus |
| **Übertragen & KI** | Rundung + Modus, Zeitformat, KI-Assistent (Anbieter, Modell, Adresse, Schlüssel, „Verbindung testen") | keine Rundung · 1:30 · KI aus |
| **Daten** | Datenbank laden/neu/löschen, Backup-Ordner + Aufbewahrung + „Öffnen", Benutzer/Projekte ausblenden, Logdatei | `<DB-Ordner>/backups` · 7 Tage |

### Datenspeicherung

- **Format**: SQLite (`data/wotiti.db`)
- **Tabellen**: `users`, `projects`, `events` (Arbeitszeiten), `break_events` (Pausen)
- **Backup**: automatisch einmal täglich beim Start (Ordner und Aufbewahrung unter Einstellungen › Daten; z. B. Netzlaufwerk/OneDrive); manuell: `.db`-Datei kopieren. Die Datenbank ist nicht verschlüsselt; für sensible Daten wird Festplattenverschlüsselung empfohlen (BitLocker, LUKS).

### Session-Schutz

Bei aktivem Timer wird beim Schließen eine Bestätigung angefordert. Nicht beendete Sessions werden bei Neustart wiederhergestellt.

---

## Analysekomponente (Work Time Insights)

### KW-Report (v2.3.0)

Erster Tab des Dashboards: die **Kalenderwochen-Matrix** Projekt × Mo–So in **H:MM** — exakt die Werte für den manuellen Übertrag ins Firmensystem. Mit KW-Navigation (‹ ›), Zeilen-/Spaltensummen, ✓ an bereits übertragenen Tagen (Tooltip zeigt Übertragungsdatum), ° markiert Tagesnotizen (Volltext im Tooltip) und einem Hinweis-Badge für offene (nicht übertragene) Tage. Der frühere Tab „Erweitert" (Cluster/Regression/Benutzer-ANOVA) wurde entfernt; „Projekt-Unterschiede" lebt jetzt im Tab „Projekte & Muster".


Interaktives Dashboard, erreichbar unter `http://localhost:8050` (Port konfigurierbar). Das Dashboard wird im Hintergrund gestartet, sobald der Timer aktiv ist.

### Tab 1: KW-Report

Kalenderwochen-Matrix Projekt × Mo–So in H:MM mit ✓ (übertragen), Notiz-Markern und Offen-Badge — siehe Abschnitt oben.

### Tab 2: Übersicht

Eckdaten der geladenen Datenbasis: Gesamtstunden, Zeitraum, Arbeitstage, Sessions, Projekte/Benutzer, Datenqualitäts-Badges (offene Sessions, Wochenend-/Feiertags-Einträge). Datums- und Projektfilter wirken hier, der Wochenend-Schalter bewusst nicht.

### Tab 3: Grundlagen

Stunden pro Projekt (Kreisdiagramm), Gesamtstunden und Ø Stunden pro Tag. Bei nur einem Benutzer werden die Vergleichs-Controls automatisch ausgeblendet.

### Tab 4: Projekte & Muster

Projektzeit-Statistiken, Tägliche Projektstunden (eine Linie je Projekt), Projektwechsel, Ø Startzeit pro Projekt, Startzeit- und Session-Dauer-Verteilung, Projekt-Unterschiede (explorativ).

### Tab 5: Zeitreihen

Wöchentliche Durchschnittsstunden (Schlüssel `JJJJ-KWnn`, jahresübergreifend eindeutig), Wochentags-Muster (Ø je gearbeitetem Tag, mit Stichproben-Anzahl im Hover), Aktivitäts-Heatmap, Arbeit vs. Pause.

Alle Zeiten erscheinen in Tooltips/Beschriftungen als **H:MM** — identisch zur App. Globale Filter: Datumsbereich (mit Schnellwahl „Diese Woche / Letzte Woche / Alles"), Projekte, Wochenend-Schalter (Startzustand aus der Config, danach gewinnt der Schalter).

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
   │ (wotiti.db)   │
   └───────┬───────┘
           │
           ↓ liest
   ┌─────────────────────┐
   │ Work Time Insights  │ ← Dashboard
   │  (Dash/Plotly)      │
   └─────────────────────┘
       (http://localhost:8050)
```

Das System ist vollständig offline: keine API-Aufrufe, keine Telemetrie, keine Cloud-Anbindung.

---

## Erste Schritte

### 1. Benutzer und Projekt anlegen

1. „Benutzer verwalten" öffnen → Name eingeben → Hinzufügen
2. Projekt-Dropdown → Projektname eingeben → Enter

### 2. Erste Zeiterfassung

1. **START** (`Ctrl+S`) → Timer läuft
2. Nach 25 min: **PAUSE** (`Ctrl+P`) → kurze Pause
3. Weiterarbeiten: **START** erneut
4. Fertig: **STOP** (`Ctrl+E`) → Session wird gespeichert

### 3. Dashboard nutzen

Browser öffnen: `http://localhost:8050` → Tab wählen → Daten analysieren.

---

## Typische Arbeitsabläufe

### Pomodoro-Workflow

```
08:00 → Projekt wählen, START
08:25 → PAUSE (Auto-Vorschlag)
08:30 → START (neuer Block)
08:55 → STOP
```

### Mehrere Projekte am Tag

```
09:00–09:45  "Team-Meeting"     → 45 min
10:00–12:00  "Dokumentation"    → 120 min
13:30–15:00  "Bug-Fixes"        → 90 min
```

Mittagspause wird nicht erfasst.

---

## Best Practices

**Empfohlen:**

- Täglich Sessions starten – Konsistenz verbessert Datenqualität
- Pausen eintragen – ermöglicht Produktivitätsanalysen
- Projektnamen konsistent halten – „Projekt A" ≠ „Project A"
- Wöchentlich Dashboard reviewen
- Regelmäßig Backup der `.db`-Datei erstellen

**Zu vermeiden:**

- Mehrere Timer gleichzeitig (DB-Konflikte)
- Port-Konflikte mit anderen Anwendungen auf 8050

---

## Troubleshooting

### Dashboard zeigt alte oder keine Daten

1. Browser-Cache leeren (`Ctrl+Shift+R`)
2. Prüfen ob Timer aktiv ist (Dashboard startet mit dem Timer)
3. Port-Einstellungen prüfen

### Mini-Modus nicht sichtbar

`Ctrl+M` drücken, um Fenstergröße zu wechseln, dann repositionieren. Bei Bedarf WoTiTi neu starten.

### Datenexport

Direkter CSV-Export ist geplant. Workaround: SQLite-Datenbank mit [SQLiteBrowser](https://sqlitebrowser.org/) öffnen oder per Python-Script exportieren:

```python
import sqlite3, pandas as pd
df = pd.read_sql("SELECT * FROM events", sqlite3.connect("data/wotiti.db"))
df.to_csv("export.csv")
```

---

## Erweiterte Nutzung

### Datenbank-Speicherort ändern

Einstellungen → Datenbank-Pfad → neuen Pfad eingeben → Neustart.

### Mehrere Instanzen

Separate Ordner mit separaten Konfigurationen verwenden. Beispiel:

- Instanz 1: Port 8050, DB `data/wotiti.db`
- Instanz 2: Port 8051, DB `data2/wotiti.db`

---

## Weitere Ressourcen

- [Installation](../installation/index.md) – Installationsanleitung
- [Contributing](../contributing-guide.md) – Für Entwickler
- [GitHub Repository](https://github.com/grenzenloseSchublade/wotiti) – Quellcode, Issues, Discussions
