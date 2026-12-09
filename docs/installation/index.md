---
description: "WoTiTi Installationsanleitung – Download, Update, Quellcode-Setup und Build-Anleitung für Linux und Windows."
---

# Installation und Quickstart

WoTiTi kann auf **3 verschiedene Wege** installiert werden:

1. **[Vorgebaute Binärdatei](#vorgebaute-binaerdatei)** – einfachste Methode, empfohlen
2. **[Aus Quellcode](#aus-quellcode)** – für Entwickler & Contributor
3. **[Selbst bauen](#selbst-bauen)** – für Anpassungen

Bereits installiert? → **[Update auf eine neue Version](#update)**

---

## Systemanforderungen

| Anforderung | Minimum |
|-------------|---------|
| **OS** | Windows 10/11 (x64) oder Linux (x64) |
| **RAM** | 512 MB (empfohlen: 2 GB) |
| **Speicher** | ca. 400–500 MB entpackt (Download ca. 160–190 MB) |
| **Python** | 3.10–3.13 (nur für Quellcode-Variante) |

---

## Option 1: Vorgebaute Binärdatei (empfohlen) { #vorgebaute-binaerdatei }

Die **einfachste und schnellste** Variante – keine Installation nötig.

Alle Pakete liegen unter **[GitHub Releases → neueste Version](https://github.com/grenzenloseSchublade/wotiti/releases/latest)**. Die Dateinamen enthalten die Versionsnummer:

- Windows: `wotiti_<version>-win-x64.zip` – aktuell [wotiti_2_6_1-win-x64.zip](https://github.com/grenzenloseSchublade/wotiti/releases/download/v2.6.1/wotiti_2_6_1-win-x64.zip)
- Linux: `wotiti_<version>-linux-x64.zip` – aktuell [wotiti_2_6_1-linux-x64.zip](https://github.com/grenzenloseSchublade/wotiti/releases/download/v2.6.1/wotiti_2_6_1-linux-x64.zip)

Jedes ZIP enthält einen Ordner `wotiti` mit dem Programm, dem Datenordner `data` (leere Datenbank, Beispieldaten, Sounds) und Hilfsskripten unter `tools`.

### Windows (x64)

1. `wotiti_<version>-win-x64.zip` von der [Release-Seite](https://github.com/grenzenloseSchublade/wotiti/releases/latest) herunterladen
2. In einen eigenen Ordner entpacken (Explorer: Rechtsklick → „Alle extrahieren...“), z. B. nach `C:\Users\<Name>\wotiti_2_6_1`
3. Im Ordner `wotiti` auf `wotiti.exe` doppelklicken
4. Windows-SmartScreen-Warnung? → „Weitere Informationen“ → „Trotzdem ausführen“

!!! info "Hinweis"
    Der erste Start kann etwas länger dauern. Autostart lässt sich in WoTiTi unter **Extras → Einstellungen... → Erfassung → „Mit Windows starten“** einschalten.

### Linux (x64)

1. `wotiti_<version>-linux-x64.zip` von der [Release-Seite](https://github.com/grenzenloseSchublade/wotiti/releases/latest) herunterladen
2. Entpacken und starten:
   ```bash
   unzip wotiti_2_6_1-linux-x64.zip -d wotiti_2_6_1
   cd wotiti_2_6_1/wotiti
   ./wotiti
   ```

!!! tip "Tipp"
    Falls die Anwendung nicht startet, die Datei ausführbar machen: `chmod +x wotiti`. Autostart im Desktop: `tools/enable_autostart.sh` (rückgängig mit `tools/disable_autostart.sh`).

---

## Wo liegen meine Daten? { #daten }

Alle Daten liegen im Ordner `data`:

| Start | Ordner `data` |
|-------|---------------|
| EXE / Binärdatei | neben `wotiti.exe` bzw. `wotiti` |
| Aus Quellcode | in der Repository-Wurzel (`wotiti/data`) |

Darin: `app_database.db` (Datenbank), `config.json` (Einstellungen), `backups/` (tägliche Sicherungen der Datenbank, Ordner in den Einstellungen änderbar) und `wotiti.log` (Logdatei). Eine Datenbank an anderem Ort (z. B. Netzlaufwerk) lässt sich unter **Datei → Datenbank laden...** oder **Extras → Einstellungen... → Daten** wählen; der Pfad steht dann in `config.json`.

---

## Update auf eine neue Version { #update }

Das Release-ZIP enthält eine **leere** Datenbank. Deshalb nie über die alte Installation entpacken, sondern so vorgehen:

1. **WoTiTi beenden** (laufende Sitzung vorher stoppen).
2. Den alten Ordner `data` **sichern** (z. B. als ZIP kopieren).
3. Die neue Version in einen **neuen Ordner** entpacken (siehe [Option 1](#vorgebaute-binaerdatei)).
4. Den alten Ordner `data` in den neuen Ordner `wotiti` kopieren und die vorhandenen Dateien ersetzen.
5. Die neue Version starten. Ab v2.6.1 nutzt sie automatisch die Datenbank im **neuen** Ordner und stellt einen vorhandenen Eintrag „Mit Windows starten“ auf die neue `wotiti.exe` um. Zur Kontrolle: **Extras → Einstellungen... → Daten → „Aktive Datenbank“**.
6. Nur bei Updates von Versionen vor v2.6.1 mit einer Datenbank, die bewusst im `data`-Ordner einer **anderen** Installation liegt: diese über **Datei → Datenbank laden...** erneut wählen.
7. Läuft alles, kann der alte Ordner gelöscht werden.

!!! tip "Datenbank außerhalb des Programmordners"
    Liegt die Datenbank an einem eigenen Ort (z. B. Netzlaufwerk), reicht es, `data/config.json` in die neue Installation zu kopieren.

Beim ersten Start ergänzt WoTiTi die Datenbank bei Bedarf automatisch um neue Tabellen; bestehende Daten bleiben erhalten. Einstellungen älterer Versionen werden übernommen.

---

## Option 2: Aus Quellcode { #aus-quellcode }

Ideal für **Entwickler** und wenn Du die neueste **Development-Version** testen möchtest.

### Voraussetzungen

- **Git** installiert: [git-scm.com](https://git-scm.com)
- **Python 3.10–3.13** installiert: [python.org](https://www.python.org/downloads) (unter Linux mit Tk, z. B. Paket `python3-tk`)
- Terminal bereits geöffnet

### Installation

```bash
# 1. Repository klonen
git clone https://github.com/grenzenloseSchublade/wotiti.git
cd wotiti

# 2. Umgebung einrichten (einmalig)
pip install uv
uv sync --extra stats

# 3. Anwendung starten
uv run python src/main.py
```

#### Detaillierte Schritte

**Schritt 1: Repository klonen**

```bash
git clone https://github.com/grenzenloseSchublade/wotiti.git
cd wotiti
```

**Schritt 2: Abhängigkeiten installieren**

WoTiTi nutzt **uv** – einen schnellen Python-Package-Manager:

```bash
# uv global installieren (einmalig)
pip install uv

# Projekt-Abhängigkeiten installieren
uv sync --extra stats
```

Dies erstellt eine isolierte Python-Umgebung im Ordner `.venv`. Die Extras:

| Extra | Inhalt | Nötig für |
|-------|--------|-----------|
| `stats` | Dash, Plotly, SciPy, statsmodels u. a. | Auswertungs-Dashboard |
| `dev` | pytest, ruff, pre-commit, PyInstaller | Tests, Lint, Build |

Alles auf einmal: `uv sync --all-extras`. Ohne `stats` läuft die Zeiterfassung, nur das Dashboard startet nicht.

**Schritt 3: WoTiTi starten**

```bash
uv run python src/main.py
```

Die **Erfassungskomponente (Timer)** startet sofort.

!!! info "Dashboard öffnen"
    Das **Auswertungs-Dashboard** startet erst bei Bedarf: **Extras → Auswertung (Dashboard)** öffnet es im Browser unter `http://127.0.0.1:8052` (ist der Port belegt, wird der nächste freie genommen). Der Port lässt sich unter **Extras → Einstellungen... → Anzeige** ändern (wirksam nach Neustart).

---

## Option 3: Selbst bauen (Build) { #selbst-bauen }

Falls Du eine **angepasste Version** bauen möchtest. Gebaut wird immer auf dem Zielsystem (Windows-EXE unter Windows, Linux-Binärdatei unter Linux).

!!! note "Offizielle Releases"
    Die Pakete auf der Release-Seite baut GitHub Actions automatisch, sobald ein Versions-Tag (`v*`) gepusht wird (`.github/workflows/release.yml`). Selbst bauen ist nur für eigene Anpassungen nötig.

### Voraussetzungen

Wie bei Option 2 (Git, Python 3.10–3.13, uv). Die Build-Skripte installieren die nötigen Extras (`stats`, `dev` inkl. PyInstaller) selbst per `uv sync --extra stats --extra dev`.

### Linux Build

```bash
cd wotiti
./build.sh
```

Ausgabe: Ordner `dist/wotiti/` mit der Binärdatei `dist/wotiti/wotiti`, dem Datenordner `data` (leere Datenbank) und `tools/`.

### Windows Build

```powershell
cd wotiti
.\build_windows.ps1
```

Ausgabe: Ordner `dist\wotiti\` mit `dist\wotiti\wotiti.exe`, `data` und `tools`.

!!! tip "Tipp"
    Blockiert PowerShell das Skript, für die aktuelle Sitzung erlauben: `Set-ExecutionPolicy -Scope Process Bypass`. Administratorrechte sind nicht nötig. Der Build dauert einige Minuten.

---

## Verifizierung: Installation erfolgreich?

Nach der Installation solltest Du folgende Punkte prüfen:

- [ ] **Timer-Fenster** öffnet sich beim Start
- [ ] **Buttons** (Start, Pause, Stop) sind klickbar
- [ ] **Tastenkürzel** funktionieren (z. B. `Strg+S` für Start)
- [ ] **Benutzer** ist vorausgewählt (Windows-Anmeldename); weitere über **Datei → Neuer Benutzer...**
- [ ] **Projekt anlegen** über den Knopf **Neu...** neben der Projektauswahl
- [ ] **Mini-Modus** schaltbar (`Strg+M`)
- [ ] **Dashboard** öffnet sich über **Extras → Auswertung (Dashboard)** im Browser

!!! success "Alles funktioniert?"
    Die Installation ist abgeschlossen. Siehe [Dokumentation](../guide/dokumentation.md) für nächste Schritte.

---

## Troubleshooting

### Problem: "Permission denied" (Linux)

**Fehler:**
```bash
./wotiti: Permission denied
```

**Lösung:**
```bash
chmod +x wotiti
./wotiti
```

### Problem: "Windows Defender / SmartScreen warnt"

Die EXE ist nicht signiert; PyInstaller-Programme werden deshalb manchmal als verdächtig eingestuft (falsch positiv).

**Lösung:**
1. Klick auf „Weitere Informationen“
2. Klick auf „Trotzdem ausführen“
3. Die Warnung kommt nur beim ersten Start

Nur Pakete von der offiziellen [Release-Seite](https://github.com/grenzenloseSchublade/wotiti/releases/latest) verwenden.

### Problem: "Dashboard öffnet sich nicht"

**Lösungen:**
1. In der Konsole von WoTiTi bzw. in `data/wotiti.log` nach der Fehlermeldung schauen.
2. Aus dem Quellcode: ist das Extra `stats` installiert? → `uv sync --extra stats`
3. Port in **Extras → Einstellungen... → Anzeige** ändern (z. B. 8060) und WoTiTi neu starten; prüfen, ob der Port von einer anderen Anwendung belegt ist (`lsof -i :8052` unter Linux).

### Problem: "Python not found" (beim Quellcode-Start)

**Fehler:**
```bash
python: command not found
```

**Lösung:**
1. Python 3.10–3.13 von [python.org](https://www.python.org/downloads) installieren
2. Terminal neu öffnen (unter Windows ggf. neu anmelden)
3. Erneut `uv sync --extra stats` und `uv run python src/main.py` versuchen

### Problem: Leere Liste nach einem Update

Die neue Version wurde über die alte entpackt oder nutzt die leere Datenbank aus dem ZIP. → Datenbank aus der Sicherung bzw. dem alten Ordner zurückholen und wie unter **[Update](#update)** beschrieben vorgehen. Tägliche Sicherungen liegen in `data/backups/`.

### Problem: Datenbank-Fehler beim Start

**Fehler:**
```
sqlite3.OperationalError: database is locked
```

**Lösung:**
1. Sicherstellen, dass nicht **mehrere WoTiTi-Installationen** (oder zwei Rechner über ein Netzlaufwerk) gleichzeitig dieselbe Datenbank nutzen
2. Dateirechte prüfen: `ls -l data/` (Linux)
3. Datenbank **nicht löschen** – bei einer beschädigten Datei die jüngste Sicherung aus `data/backups/` zurückkopieren

---

## Nächste Schritte

- **[Dokumentation](../guide/dokumentation.md)** – Funktionsreferenz und Arbeitsabläufe
- **[GitHub Repository](https://github.com/grenzenloseSchublade/wotiti)**
- **[GitHub Issues](https://github.com/grenzenloseSchublade/wotiti/issues)** – Bug berichten

---

Noch Fragen? → [Öffne ein Issue auf GitHub](https://github.com/grenzenloseSchublade/wotiti/issues/new)
