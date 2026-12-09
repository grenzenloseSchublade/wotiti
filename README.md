# WoTiTi - Work Time Tracker and Insights

**[Zur Dokumentation](https://grenzenloseSchublade.github.io/wotiti/)** | [Jetzt herunterladen](https://github.com/grenzenloseSchublade/wotiti/releases/latest) | [Bugs berichten](https://github.com/grenzenloseSchublade/wotiti/issues)

---

WoTiTi ist ein **lokal ausführbares System zur Zeiterfassung und Arbeitszeitanalyse** mit integrierter Pomodoro-Methode. Die Anwendung besteht aus zwei funktional getrennten Komponenten:

1. **Work Time Timer**: Erfassungskomponente auf Basis von tkinter
2. **Work Time Insights**: Analysekomponente auf Basis von Dash und Plotly

## Kurzüberblick

WoTiTi ist eine lokal ausführbare Desktop-Anwendung zur Erfassung von Arbeitszeiten mit zugehörigem Analyse-Dashboard.

**Zielsetzung**
- operative Erfassung von Arbeits- und Pausenphasen mit geringer Interaktionslast
- lokale, reproduzierbare Speicherung ohne externe Infrastruktur
- getrennte analytische Auswertung derselben Datenbasis

**Kernmerkmale**
- Start-, Pause- und Stop-Logik pro Benutzer und Projekt
- separate Persistierung von Arbeitsphasen (`events`) und Pausenphasen (`break_events`)
- Tagesnotizen je Projekt/Tag (max. 44 Wörter) mit „übertragen"-Status für den manuellen Übertrag ins Firmensystem
- Ereignisliste mit Session-Bearbeitung (Doppelklick) und manueller Nacherfassung für vergangene Tage
- Pomodoro-Unterstützung mit konfigurierbaren Arbeits- und Pausenintervallen
- Auto-Stop bei Inaktivität (rückdatiert, konfigurierbares Idle-Timeout) und bei **Rechner-Standby** (Session endet automatisch zum Zeitpunkt vor dem Standby)
- Mini-Modus als separates Always-on-top Fenster mit persistenter Position
- Wochenansicht (ISO-KW) mit Balkendiagramm, Projektfilter per Klick, **Soll/Saldo**; **Monatsübersicht** als Kalender mit Tagessummen, fehlenden Arbeitstagen, KW-Summen und optionalem **Gleitzeit-Saldo**
- **Wochenprognose** (Median der letzten 8 Wochen) mit optionalem KI-Wochenplan
- **Abwesenheiten** (Urlaub, Krank, Frei/Gleitzeittag; auch halbe Tage und Zeiträume) — senken das Soll bzw. bauen Gleitzeit ab
- **Übertragen-Ansicht** (`Strg+U`): ein Tag, eine Zeile je Projekt, optional gerundet, Zeile/Tag kopieren, abhaken
- Optionaler **KI-Assistent**: Stichpunkte → Buchungstext (Claude, GPT, andere OpenAI-kompatible Dienste oder lokal via Ollama/LM Studio; Vorschau vor dem Senden, Schlüssel DPAPI-verschlüsselt)
- Sanfte **Erinnerungen** (kein Timer läuft / offene Übertragungen / Arbeitstage ohne Eintrag) und passive **Arbeitszeitgesetz-Hinweise**
- Projekt-Schnellwahl `Strg+1…9`, Autostart mit Windows, konfigurierbarer Backup-Ordner
- Projekt und Benutzer als **Auswahllisten** (neue über „Neu...“ bzw. Menü **Datei**)
- Native Menüleiste (Datei/Sitzung/Ansicht/Extras/Hilfe); Buttonzeile nur Start/Pause/Stop/Mini
- Benutzer/Projekte in den Einstellungen **archivierbar** (ausblenden statt löschen — Daten bleiben erhalten)
- Feiertags- und Wochenend-Erkennung (konfigurierbar: Land, Region)
- Dashboard für deskriptive und visuelle Auswertungen, inkl. **KW-Report** (Projekt × Wochentag in H:MM mit Übertragen-Status — die Ansicht für den Wochen-Übertrag ins Firmensystem)
- Standalone-Builds für Linux und Windows via PyInstaller

## tl;dr - Schnellstart

### Vorgebaute Binärdatei (einfachste Methode)

**[Neueste Version herunterladen](https://github.com/grenzenloseSchublade/wotiti/releases/latest)**  
Direkt zur aktuellen Version **v2.6.1**: [Windows x64 (ZIP)](https://github.com/grenzenloseSchublade/wotiti/releases/download/v2.6.1/wotiti_2_6_1-win-x64.zip) · [Linux x64 (ZIP)](https://github.com/grenzenloseSchublade/wotiti/releases/download/v2.6.1/wotiti_2_6_1-linux-x64.zip) · [Release-Notizen](https://github.com/grenzenloseSchublade/wotiti/releases/tag/v2.6.1)

Entpacken → im Ordner `wotiti` die `wotiti.exe` (Linux: `./wotiti`) starten. Fertig!

**Update:** Neue Version in einen **neuen** Ordner entpacken (nie über die alte Installation — das ZIP enthält eine leere Datenbank), WoTiTi beenden und den alten Ordner `data` (Datenbank, `config.json`, Backups) in den neuen kopieren — vorher sichern. Datenbankpfad und Autostart stellt WoTiTi beim ersten Start selbst um; Details in der [Installationshilfe → Update](https://grenzenloseSchublade.github.io/wotiti/installation/#update).

### Aus Quellcode

Ausführung aus dem Quellcode (Python 3.10–3.13):
```bash
pip install uv
uv sync --extra stats      # --extra stats wird für das Insights-Dashboard benötigt
uv run python src/main.py
```

Für Entwicklung (Tests, Lint, Build) alle Extras installieren: `uv sync --all-extras`.

### Dev Container (Docker / VS Code / Cursor)

Für eine reproduzierbare Entwicklungsumgebung: **Ordner `wotiti` öffnen** (Repository-Wurzel mit `pyproject.toml`), nicht nur ein beliebiges Elternverzeichnis. Anschließend in der Command Palette „Dev Containers: Reopen in Container“ wählen. Die Konfiguration liegt unter [`.devcontainer/`](.devcontainer/).

- Vor dem Start legt [`.devcontainer/init.sh`](.devcontainer/init.sh) auf dem **Host** ggf. Platzhalter für fehlende Bind-Mount-Pfade an (z. B. `/mnt/wslg/PulseServer` ohne WSLg), damit Docker nicht abbricht.
- Das Dash-Dashboard nutzt standardmäßig Ports um **8052**; bei Port-Konflikten werden bis zu 20 Folgeports probiert – diese sind in der Dev-Container-Konfiguration weitergeleitet (`forwardPorts`).
- Optionale Variablen sind in [`.env.example`](.env.example) beschrieben.

### Build

Release-Pakete baut GitHub Actions automatisch beim Push eines Versions-Tags `v*` (siehe [`README_RELEASE.md`](README_RELEASE.md)). Lokal geht es weiterhin per Skript (Ergebnis: `dist/wotiti/`):

Build unter Linux:
```bash
./build.sh
```

Build unter Windows:
```powershell
.\build_windows.ps1
```

➡️ **[Detaillierte Installationshilfe →](https://grenzenloseSchublade.github.io/wotiti/installation/)**

## Motivation und Designprinzipien

WoTiTi verfolgt zwei Ziele: eine operativ einfache Erfassung von Arbeitsphasen im Alltag und eine methodisch nachvollziehbare Auswertung derselben Daten ohne externe Infrastruktur. Der Ansatz ist bewusst datenlokal und modular – die Erfassung als kleine tkinter-Anwendung, die Analyse als separates Dash/Plotly-Dashboard. Diese Trennung hält das tägliche Tracking schlank und schafft zugleich eine belastbare Grundlage für statistische und visuelle Auswertungen.

Leitprinzip der Erfassungskomponente ist funktionale Schlichtheit im Primärworkflow: Start, Pause, Stop, Benutzer- und Projektauswahl sind direkt zugänglich, ohne verschachtelte Dialoge. Die Oberfläche ist kompakt und werkzeugartig; erweiterte Funktionen (Konfiguration, Auswertung, Detailbearbeitung) bleiben vorhanden, dominieren aber den Erfassungsvorgang nicht. Anders als bei vielen kommerziellen Lösungen sind diese Funktionen weder an Lizenzstufen noch an cloudgebundene Betriebsmodelle gekoppelt – WoTiTi ist kostenlos, quelloffen und lokal betreibbar.

Zusätzlich erweitert eine strukturierte Pomodoro- und Pausenlogik die reine Zeitmessung: Pausen werden explizit erfasst und Unterbrechungen datenbasiert nachvollziehbar. Dadurch entsteht ein zweiter analytischer Blick auf Arbeitsrhythmus, Pausendisziplin und die Stabilität fokussierter Arbeitsintervalle.

Aus technischer Sicht ist das Projekt insbesondere durch folgende Eigenschaften charakterisiert:

- vollständig lokale Datenspeicherung
- reproduzierbare SQLite-basierte Datenhaltung
- explizite Trennung von operativer Eingabe und analytischer Auswertung
- Build- und Distributionspfade für Windows und Linux ohne Cloud-Abhängigkeit

WoTiTi ist damit als kompaktes, lokal betriebenes System zur Erfassung und Analyse von Arbeitszeitdaten konzipiert.

## Systemarchitektur

### Erfassungskomponente (Work Time Timer)

**Timer-Anzeige**

```
┌──────────────────────────────────────────────────────────┐
│  01:23:45      Läuft · Projekt A                Woche ›  │
│  Tag 6:30 · KW 32:15                     Pause: 00:15:00 │
└──────────────────────────────────────────────────────────┘
   ▲ Projektzeit am gewählten Tag
     (grau = Leerlauf, grün = läuft, gelb = Pause)
```

Der große Timer zeigt die Zeit des **gewählten Projekts** am **im Datumsfeld gewählten Tag** (nicht nur „heute“), daneben Status und Projekt. Die Zeile darunter summiert **alle Projekte** für Tag und Kalenderwoche (Tooltip: Projekt-Gesamtzeit über alle Tage); rechts steht die **Pausensumme** des Tages. Während einer Pause erscheint oben rechts der Pausen-Countdown.

**Datumsfeld (TT-MM-JJJJ, Eingabe auch 26.05.2026 oder 26.5.)**  
Steuert die **Ereignisliste** (nur Einträge dieses Tages) und die **angezeigten Tageswerte** (Timer, Tag-/KW-Summe, Pausensumme). Nach **Enter** oder beim Verlassen des Felds wird neu geladen; **Heute** setzt auf den aktuellen Tag und aktualisiert sofort. Ist ein **anderer Tag** gewählt, erscheint das Datumsfeld **leicht gelb** hinterlegt. Der **Live-Zähler** (laufende Session) läuft nur, wenn **heute** angezeigt wird; für vergangene Tage sieht man den gespeicherten Stand aus der Datenbank. Manuelles Neuladen über **F5** (bzw. Menü **Ansicht → Neu laden**). Nach **Bearbeiten/Löschen** eines Listeneintrags werden die Zeiten ebenfalls neu berechnet.

**Mini-Modus** (▽ Mini / △): Kompakte Always-on-top Ansicht mit Tageszeit, Drag-Support und persistenter Position.

**Wochen- und Monatsansicht**: „Woche ›" in der Timer-Kachel blendet statt der Tagesliste die Kalenderwoche (Mo–So) als Balkendiagramm ein; „Woche | Monat" schaltet auf einen Monatskalender um. Klick auf einen Tag öffnet die Übertragen-Ansicht, Klick auf ein Projekt in der Legende filtert die Woche. Wochenenden grau, Feiertage rot (Land/Region konfigurierbar). Die Monatsübersicht zeigt Tagessummen, fehlende Arbeitstage, KW-Summen, Monats-Soll/Saldo und optional den laufenden Gleitzeit-Saldo.

**Ereignisliste & Bearbeitung**  
Die Liste zeigt die Sessions des im Datumsfeld gewählten Tages, gruppiert nach Benutzer und Projekt; Dauern werden als **H:MM** dargestellt (`8:05 h`, nicht dezimal). Über eine Einstellung lässt sich die Liste auf eine **chronologische** Darstellung (Projekt je Zeile) umschalten. Ein **Doppelklick** auf eine Session öffnet den Editor (Projekt, Datum, Start-/Stop-Zeit, Notiz, Übertragungsstatus); laufende Sessions sind schreibgeschützt (Startzeit korrigieren über **Sitzung → Laufende Sitzung korrigieren...**). **Rechtsklick** bietet Bearbeiten, Weiter, Übertragen, Zeit nachtragen und Löschen (mit „Rückgängig", `Strg+Z`). Für **heute und vergangene Tage** erfasst **„+ Eintrag"** ein Start-/Stop-Paar nach; Zeitfelder verstehen `930`, `9.30`, Spannen (`9-12:30`) und Dauern (`1h30`).

**Tagesnotizen & Übertragungsstatus**  
Pro Benutzer, Projekt und Tag kann eine **Notiz** (max. 44 Wörter) erfasst werden, gedacht als Gedächtnisstütze für den **manuellen Übertrag der Zeiten in ein Firmensystem**. Ist der Übertrag erledigt, markiert die Checkbox **„übertragen"** den Projekt-Tag (mit Zeitstempel); der Status erscheint als `✓ übertragen` in der Ereignisliste und in der Wochenansicht. Notizen werden in der Liste lesbar umbrochen.

**Auto-Stop bei Inaktivität & Standby**  
Bleibt das System länger als das konfigurierte Idle-Timeout (Standard 60 min, `0` = aus) ohne Eingabe, wird eine laufende Session automatisch gestoppt — der Stop wird dabei auf den **Beginn der Inaktivität rückdatiert** (Idle-Zeit zählt nicht als Arbeitszeit; kurze Pausen unterhalb der Schwelle bleiben Arbeitszeit). Geht der Rechner in **Standby/Ruhezustand** (z. B. übers Wochenende), erkennt das die App beim Aufwachen und stoppt die Session rückdatiert auf den Zeitpunkt vor dem Standby.

**Ein Fenster (Single-Instance)**  
Ein erneuter Start der Anwendung (EXE/App unter Windows/Linux) beendet sich und holt stattdessen das **laufende WoTITI-Hauptfenster** (bzw. den **Mini-Modus**, falls aktiv) in den Vordergrund. Das betrifft **nicht** den Browser oder das Auswertungs-Dashboard. Zum Testen mehrerer Instanzen kann in `data/config.json` `single_instance` auf `false` gesetzt werden (optional auch `single_instance_port` für den reinen IPC-Port).

**Funktionsumfang**

- Drei-Zustands-Logik für Arbeitssitzungen: Start, Pause, Stop
- Mehrbenutzer-Unterstützung mit Dropdown-Auswahl
- Projektbasierte Zeiterfassung: Projekt per Auswahlliste (Buchstaben-Schnellwahl, `Strg+1…9`), neue Projekte über „Neu...“ mit Namensprüfung
- Benutzer-/Projekt-Verwaltung in den Einstellungen: Einträge archivieren (ausblenden) und wieder einblenden — Daten bleiben vollständig erhalten
- Tagesnotizen (max. 44 Wörter) und „übertragen"-Status pro Projekt/Tag
- Ereignisliste umschaltbar (nach Projekt gruppiert ⟷ chronologisch), Dauern als H:MM
- Session-Bearbeitung per Doppelklick; manuelle Nacherfassung für vergangene Tage
- Auto-Stop bei Inaktivität (rückdatiert) und Standby-Erkennung (Session endet automatisch, Stop vor dem Standby)
- **Tastenkürzel**: `Strg+S` Start, `Strg+E` Stop, `Strg+P` Pause, `Strg+M` Mini-Modus, `Strg+←/→` Tag zurück/vor, `Strg+T` Heute, `Strg+N` Notiz, `Strg+G` übertragen, `Strg+Umschalt+N` Zeit nachtragen, `Strg+U` Übertragen-Ansicht, `Strg+1…9` Projekt 1–9, `Strg+Z` Rückgängig, `F5` Neu laden (wirken, solange ein WoTiTi-Fenster den Fokus hat, auch im Mini-Modus; keine globalen Hotkeys)
- Projektwechsel per Dropdown auch bei laufender Session; Projekte per Rechtsklick umbenennen/zusammenführen/ausblenden
- **Einstellungen** in 5 Reitern (Erfassung, Anzeige, Pomodoro, Übertragen & KI, Daten): u. a. Standards, Auto-Stop, Sollzeit, Gleitzeit, Erinnerungen, Mit Windows starten, Listen-Darstellung, Feiertage, Dashboard-Port und -Farbschema, Pomodoro & Sound, Rundung, KI-Assistent, Datenbank, Backup, Verwaltung (Benutzer/Projekte archivieren), Logdatei
- Native Menüleiste (Datei/Sitzung/Ansicht/Extras/Hilfe); In-App-Konsole einklappbar mit Zeilen-Limit
- Persistente Konfiguration (`data/config.json`)
- SQLite-Datenbankintegration (users, projects, events, break_events, daily_notes, absences)
- Separate Break-Tabellenlogik für manuelle und Pomodoro-Pausen
- Automatische Bereinigung verwaister Sessions und Pausen nach unsauberem Beenden
- Echtzeit-Timer-Anzeige (Projektzeit am gewählten Tag, Tag-/KW-Summe aller Projekte, Pausensumme)
- Wochenansicht: Balkendiagramm Mo–So mit Wochennavigation (‹ ›), Projektfilter und Wochen-Übertragen-Häkchen; Monatsübersicht als Kalender
- Feiertags-Erkennung in der Wochenansicht (rot markiert, Land/Region konfigurierbar)
- Wochenend-/Feiertags-Filter für Dashboard-Statistiken (Durchschnitte, Trends)
- Session-Schutz bei App-Schließen
- Tolerante Eingabe und Normalisierung (Datum `26.5.`/`26.05.2026`, Uhrzeiten `930`/`9.30`, Dauern `1h30`)
- Log-Rotation (`data/wotiti.log`, 1 MB, 3 Backups)

### Analysekomponente (Work Time Insights)
- Datenaufbereitung mit **Polars** (schnelle, speichereffiziente Tabellenoperationen)
- Durchgehend **deutschsprachige** Oberfläche (Titel, Achsen, UI-Elemente)
- **Farbschemata**: Modern (Cyan/Pink/Gelb) & Synthwave — umschaltbar unter Einstellungen › Anzeige (wirksam nach Neustart von WoTiTi)
- Eigenes Plotly-Template `wotiti` mit definierter Farbpalette und Layoutvorgaben
- 5 Tab-Bereiche: **KW-Report**, Übersicht, Grundlagen, Projekte & Muster, Zeitreihen
- **KW-Report**: Kalenderwochen-Matrix Projekt × Mo–So in **H:MM** mit ✓ (übertragen), Notiz-Markern und Offen-Hinweis — die Ansicht für den Wochen-Übertrag ins Firmensystem
- Zeiten in Tooltips/Beschriftungen durchgängig als **H:MM** (identisch zur App)
- Globale Filter (Datum mit Schnellwahl „Diese/Letzte Woche/Alles", Projekte, Wochenenden) — sessionsicher angewandt (Mitternachts-Sessions bleiben ganz)
- Interaktive Datenvisualisierung, Arbeitsmuster- und Zeitreihen-Analysen
- CSV-Export der gefilterten Daten
- Single-User-freundlich: Vergleichs-Controls erscheinen nur bei mehreren Benutzern
- Start über **Extras → Auswertung (Dashboard)**: Der Server startet erst bei Bedarf, der Browser öffnet `http://127.0.0.1:8052` (bzw. den nächsten freien Port)

## Projektstruktur

Eine technisch tiefere Beschreibung der einzelnen Python-Module findet sich als Kommentar/Docstring direkt im jeweiligen Modulkopf (siehe Baum unten).

```
wotiti/
├── src/
│   ├── main.py              # Einstiegspunkt (GUI + Dashboard-Start, Logging, IPC)
│   ├── app.py               # GUI-Implementation (tkinter)
│   ├── week_view.py         # Wochenansicht inkl. Übertragen-Workflow
│   ├── month_view.py        # Monatsübersicht + Gleitzeit-Berechnung
│   ├── forecast.py          # Wochenprognose (Median je Wochentag)
│   ├── forecast_view.py     # Prognose-Dialog + KI-Wochenplan
│   ├── absence_dialog.py    # Abwesenheiten eintragen/entfernen
│   ├── day_list.py          # Tagesliste (Sessions, Notizen, ArbZG-Hinweise)
│   ├── transfer_view.py     # Übertragen-Ansicht + KI-Buchungstext-Dialog
│   ├── ai_assist.py         # KI-Anbindung (urllib; Anthropic / OpenAI / kompatibel / lokal), Schlüssel-Ablage
│   ├── settings_dialog.py   # Einstellungen (Reiter)
│   ├── ui_widgets.py        # Geteilte UI-Bausteine (Tooltip, Projektfarben)
│   ├── db_helper.py         # Datenbankoperationen (SQLite)
│   ├── idle_monitor.py      # OS-Idle-Erkennung (Windows user32 / Linux X11)
│   ├── single_instance.py   # Single-Instance-IPC (TCP-Port + Windows-Mutex)
│   ├── stats_dashboard.py   # Analyse-Dashboard (Dash)
│   ├── stats_calculations.py # Statistische Berechnungen
│   ├── stats_plotting.py    # Visualisierungsfunktionen (Plotly)
│   ├── stats_generator.py   # Testdatengenerierung
│   ├── utils.py             # Hilfsfunktionen, Pfade, Konfiguration & Themes
│   └── assets/
│       ├── style.css        # Dashboard-Styles
│       ├── wotiti.ico       # App-/Taskbar-Icon
│       └── wotiti_preview.png
├── data/                    # Laufzeitdaten (app_database.db, config.json, backups/, sounds, Log)
├── scripts/                 # Demo-DB-Generator, optionale Datums-Migration
├── docs/ + mkdocs.yml       # Dokumentations-Webseite (GitHub Pages)
├── .github/                 # CI-, Release- und Doku-Workflows, Release-Notizen
├── tests/
│   ├── conftest.py             # Isoliert Config + DB je Test
│   ├── test_app.py             # Hauptfenster: Sitzungen, Paarung, Editor, Notizen, Idle/Standby
│   ├── test_db_helper.py       # Datenbank: Paarung, Dauern, Migration, Backup, Heartbeat
│   ├── test_dst.py             # Zeitumstellung (Europe/Berlin)
│   ├── test_entry_helpers.py   # Eingabe-Parser, Umbenennen, Undo
│   ├── test_utils.py           # Config, Arbeitstage/Feiertage, Notizen, ArbZG
│   ├── test_week_view.py       # Wochenansicht
│   ├── test_month_view.py      # Monatsübersicht, Gleitzeit, Timer-Kachel
│   ├── test_absences.py        # Abwesenheiten
│   ├── test_transfer.py        # Übertragen-Ansicht, Rundung, KI-Übernahme
│   ├── test_ai.py              # KI-Anbindung: Schlüssel, HTTPS, Anbieter, Requests
│   ├── test_forecast.py        # Wochenprognose
│   ├── test_reminders.py       # Erinnerungen (kein Timer, Übertragen, fehlende Tage)
│   ├── test_settings.py        # Einstellungen, Projektwahl
│   ├── test_idle_monitor.py    # Idle-Erkennung
│   ├── test_single_instance.py # Einzelinstanz-Sperre
│   ├── test_stats_calculations.py # Statistik-Funktionen
│   └── test_dashboard.py       # Dashboard-Start und Cache
├── build.sh                # Linux Build-Skript
├── build_windows.ps1       # Windows Build-Skript
├── wotiti.spec             # PyInstaller-Spezifikation (von den Build-Skripten genutzt)
├── pyproject.toml          # uv/pyproject-Konfiguration (Feld `version` = App-Version)
└── README.md
```

## Fachliches Kernmodell

Die Anwendung arbeitet mit logisch getrennten Datentypen:

- `events` für Arbeitsphasen
- `break_events` für Pausenphasen und Pomodoro-bezogene Unterbrechungen
- `daily_notes` für Tagesnotizen je Benutzer/Projekt/Tag inkl. Übertragungsstatus (`transferred`, `transferred_at`)
- `absences` für Abwesenheiten je Benutzer/Tag (Urlaub, Krank, Frei; ganzer oder halber Tag)

Für Pausen werden zusätzlich fachliche Metadaten gespeichert, darunter:

- `break_kind`
- `is_auto`
- `source`
- `pomodoro_cycle`
- `work_interval_minutes`

Dadurch lassen sich Arbeitszeit, Pausenverhalten und Pomodoro-Rhythmus analytisch getrennt betrachten.


## Qualitätssicherung

- Linting und Formatprüfung mit `ruff`
- atomare Schreibvorgänge für `config.json`
- Log-Rotation nach `data/wotiti.log`
- Tests für GUI- und Datenbanklogik unter `tests/`
- CI (`.github/workflows/ci.yml`): `ruff check`, `ruff format --check` und `pytest` unter Xvfb auf Python 3.10 und 3.13

```bash
uv sync --all-extras
uv run ruff check .
uv run ruff format --check .
uv run pytest tests/ -q      # unter Linux ohne Display: xvfb-run -a uv run pytest tests/ -q
```

## Konfiguration

Die Laufzeitkonfiguration wird in `data/config.json` gespeichert (Standardwerte in `src/utils.py`, `DEFAULT_CONFIG`). Der Ordner `data` liegt bei der EXE neben `wotiti.exe`, beim Start aus dem Quellcode in der Repository-Wurzel; dort liegen auch `app_database.db`, `backups/` und `wotiti.log`.

Wichtige Konfigurationsschlüssel:

- `database_path` – aktive Datenbank (relativ zu `data/`, wenn sie dort liegt, sonst absolut)
- `default_user`, `default_project` – Standardbenutzer (Default: Windows-Anmeldename) / -projekt (`""` = zuletzt genutztes, gemerkt in `last_project`)
- `dashboard_port` – Port des Insights-Dashboards (bei Konflikt werden Folgeports probiert)
- `theme` – Farbschema des Dashboards (`Modern` / `Synthwave`)
- `pomodoro_*` – Pomodoro-/Pausen-Parameter (Arbeits-/Pausenlängen, Auto-Pause, Sound)
- `pomodoro_sound_local_path` – Sounddatei; `mini_window_position`, `window_geometry` – Fenster-Positionen
- `idle_timeout_minutes` – Auto-Stop bei Inaktivität (Default 60, `0` = aus)
- `target_hours` – Sollstunden Mo–So (Soll/Saldo in der Wochenansicht, Erinnerungen)
- `transfer_round_minutes`, `transfer_round_mode`, `transfer_time_format` – Rundung/Format der Übertragen-Ansicht
- `remind_no_timer`, `remind_window`, `remind_transfer` – Erinnerungen; `arbzg_hints`, `arbzg_max_daily_hours`, `arbzg_rest_hours` – Arbeitszeitgesetz-Hinweise
- `backup_dir`, `backup_keep` – Tages-Backup (leer = `<DB-Ordner>/backups`)
- `ai_enabled`, `ai_provider` (`anthropic`/`openai`/`compatible`/`local`), `ai_base_url`, `ai_model`, `ai_api_key` (DPAPI-verschlüsselt; Umgebungsvariable `WOTITI_AI_KEY` bzw. `ANTHROPIC_API_KEY`/`OPENAI_API_KEY` hat Vorrang) – optionaler KI-Assistent
- `balance_start_date`, `balance_start_hours` – Gleitzeit-Saldo ab Stichtag (leer = aus)
- `remind_missing` – Erinnerung an Arbeitstage ohne Eintrag (laufende und vorige Woche)
- `holiday_country`, `holiday_subdiv` – Land/Region für Feiertags-Erkennung (z. B. `DE` / `NW`)
- `exclude_weekends_in_averages`, `include_holidays_in_exclusion`, `count_weekend_work` – Wochenend-/Feiertags-Filter für Statistiken
- `entry_list_chronological` – Ereignisliste chronologisch statt nach Projekt gruppiert
- `single_instance` (+ optional `single_instance_port`) – Ein-Fenster-Verhalten
- `project_colors` – feste Farbzuordnung je Projekt in der Wochenansicht

## Bekannte Einschränkungen

- Timestamp-Konvertierung bei ungewöhnlichen Formaten
- CPU-Last bei komplexen Dashboard-Analysen
- Port- und Farbschema-Änderungen werden erst nach einem Neustart von WoTiTi wirksam

## Geplante Erweiterungen

- Weitere Export-Funktionen für Analysen (über den CSV-Export hinaus)
- Endnutzer-Docker-Image (optional; Entwicklung: siehe Dev Container oben)

## Mitwirkung

1. Repository forken
2. Feature-Branch anlegen
3. Änderungen committen
4. Pull Request erstellen

## Lizenz

Dieses Projekt ist unter der [MIT-Lizenz](LICENSE) lizenziert.