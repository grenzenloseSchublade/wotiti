# WoTiTi Release Guide

Diese Datei beschreibt den vollständigen Release-Prozess für WoTiTi und erklärt ausführlich, wie du Dateien in GitHub veröffentlichst.

## Ziel dieses Dokuments

- Reproduzierbarer Release-Prozess für neue Versionen
- Saubere Trennung zwischen Quellcode und Binärdateien
- Klare Anleitung für Veröffentlichung per Git, GitHub Web UI und GitHub CLI

## Kurzantwort: Ist „Publish your first package“ relevant?

In diesem Projekt: **nein, in der Regel nicht**.

„Publish your first package“ bezieht sich auf das Veröffentlichen von Bibliotheken/Packages in Registries (z. B. npm, PyPI, GitHub Packages). WoTiTi ist primär eine Anwendung mit Release-Artefakten (ZIP/EXE).

Relevant wird das Thema nur, wenn du bewusst ein eigenes Python-Paket oder npm-Paket aus diesem Repository heraus veröffentlichen willst.

## Automatisch per GitHub Actions (empfohlen, ab v2.6.0)

1. Version in `pyproject.toml`, `uv.lock` und `src/utils.py` (`APP_VERSION`) setzen.
2. Release-Notizen anlegen: `.github/release-notes/v<VERSION>.md`.
3. Committen, pushen, Tag setzen und pushen:

```bash
git tag v<VERSION>
git push origin v<VERSION>
```

Der Workflow `.github/workflows/release.yml` baut die Windows- und Linux-ZIPs (`wotiti_<VERSION_US>-win-x64.zip`, `wotiti_<VERSION_US>-linux-x64.zip`, z. B. `wotiti_2_6_1-win-x64.zip`) mit `build_windows.ps1` bzw. `build.sh` auf sauberen Runnern (Python 3.12) und legt das Release mit den Notizen an. Fehlt `.github/release-notes/v<VERSION>.md`, bricht der Workflow ab. Manuell nachbauen: Actions → Release → „Run workflow" mit dem vorhandenen Tag.

Läuft der Workflow für ein bestehendes Release erneut, werden nur die ZIPs ersetzt — die Release-Notizen bleiben unverändert. Geänderte Notizen nachziehen mit:

```bash
gh release edit v<VERSION> --notes-file .github/release-notes/v<VERSION>.md
```

Vorher sollte die CI (`.github/workflows/ci.yml`: ruff, pytest unter Python 3.10 und 3.13) auf `main` grün sein.

Die folgenden Abschnitte beschreiben den manuellen Weg.

## Release-Strategie für WoTiTi

- Quellcode bleibt im Repository.
- Build-Artefakte (EXE/ZIP) werden nicht eingecheckt.
- Veröffentlichte Binärdateien gehen als Assets an ein GitHub Release.

Damit bleibt das Repo klein, nachvollziehbar und CI-freundlich.

## Voraussetzungen

- Git installiert
- GitHub-Konto mit Schreibrechten auf das Repository
- Für Linux-Build: Linux-System mit Python 3.10–3.13 und uv
- Für Windows-Build: Windows 10/11 mit Python 3.10–3.13 und uv
- Optional: GitHub CLI (`gh`) installiert und eingeloggt (`gh auth login`)

## Schritt 1: Linux-Build erstellen

Auf einem Linux-System im Repository ausführen:

```bash
./build.sh
```

Erwartetes Ergebnis: ein lauffähiger Ordner unter `dist/wotiti` (inkl. `data/` mit leerer `app_database.db`, ohne `config.json`).

Linux-Artefakt zippen (Version einmal setzen, an `version` in `pyproject.toml` angleichen):

```bash
VERSION=2.6.1
VERSION_US=${VERSION//./_}   # für Dateinamen: 2.6.1 → 2_6_1

# Aus dist/ heraus zippen: das ZIP enthält dann (wie im Release-Workflow) den Ordner wotiti/
(cd dist && zip -r "wotiti_${VERSION_US}-linux-x64.zip" wotiti)
```

Optional prüfen:

```bash
ls -lh "dist/wotiti_${VERSION_US}-linux-x64.zip"
```

## Schritt 2: Windows-Build erstellen

Auf einem Windows-System im Repository ausführen:

```powershell
.\build_windows.ps1
```

Erwartetes Ergebnis: ein lauffähiger Ordner unter `dist\wotiti`.

## Schritt 3: Windows-Artefakt zippen

Version einmal setzen (an `version` in `pyproject.toml` angleichen):

```powershell
$version = "2.6.1"
$versionUs = $version -replace '\.', '_'   # für Dateinamen: 2.6.1 → 2_6_1

Compress-Archive -Path dist\wotiti -DestinationPath "dist\wotiti_${versionUs}-win-x64.zip"
```

Optional prüfen:

```powershell
Get-Item "dist\wotiti_${versionUs}-win-x64.zip"
```

Hinweis: Für ein gemeinsames Release werden zwei Dateien benötigt (`<VERSION>` steht für die Version mit Unterstrichen, z. B. `2_6_1`):

- `dist/wotiti_<VERSION>-linux-x64.zip`
- `dist/wotiti_<VERSION>-win-x64.zip`

Wenn beide Builds auf unterschiedlichen Rechnern erstellt werden, eine der ZIP-Dateien auf den Release-Rechner kopieren.

## Schritt 4: Code-Stand committen und Tag setzen

Auf deinem Entwicklungsrechner:

```bash
VERSION=2.6.1   # falls noch nicht gesetzt (siehe Schritt 1)

git status
git add -A
git commit -m "release: v${VERSION}"
git push origin main

git tag "v${VERSION}"
git push origin "v${VERSION}"
```

Hinweis: Ersetze `main` und `VERSION` durch deinen tatsächlichen Branch/Versionsstand.

## Schritt 5: GitHub Release erstellen (beide Assets direkt downloadbar)

### Variante A: Mit GitHub CLI (empfohlen)

Wenn beide ZIP-Dateien lokal vorliegen:

```bash
VERSION=2.6.1   # falls noch nicht gesetzt (siehe Schritt 1)
VERSION_US=${VERSION//./_}

gh release create "v${VERSION}" \
	"dist/wotiti_${VERSION_US}-win-x64.zip" \
	"dist/wotiti_${VERSION_US}-linux-x64.zip" \
	--title "WoTiTi v${VERSION}" \
	--notes-file ".github/release-notes/v${VERSION}.md"
```

Falls das Release bereits existiert, können Assets nachträglich ergänzt werden:

```bash
gh release upload "v${VERSION}" "dist/wotiti_${VERSION_US}-win-x64.zip" "dist/wotiti_${VERSION_US}-linux-x64.zip" --clobber
```

Wenn ZIP-Dateien noch nicht auf dem Rechner liegen, zuerst übertragen (SCP, Cloud, USB), dann obigen Befehl nutzen.

### Variante B: Über GitHub Weboberfläche

1. Repository auf GitHub öffnen.
2. Rechts in der Seitenleiste auf „Releases" klicken.
3. „Draft a new release" wählen.
4. Tag auswählen oder neu anlegen (z. B. `v2.6.1` — aktuelle Version einsetzen).
5. Release-Titel vergeben (z. B. `WoTiTi v2.6.1`).
6. Notizen aus `.github/release-notes/v<VERSION>.md` eintragen.
7. Unter „Attach binaries" beide Dateien hochladen:
	- `wotiti_<VERSION>-win-x64.zip`
	- `wotiti_<VERSION>-linux-x64.zip`
8. „Publish release" klicken.

## Datei in GitHub veröffentlichen: Welche Wege gibt es?

Je nach Ziel gibt es drei saubere Wege:

### 1) Datei als Quellcode ins Repository (Git)

Nutze das für kleine, versionierbare Dateien (Code, Doku, Konfig):

```bash
git add path/to/file
git commit -m "docs: add file"
git push origin main
```

Ergebnis: Datei ist Teil des Repositories und jeder Commit-Historie.

### 2) Datei direkt in GitHub hochladen (Web UI)

Nutze das für schnelle Einzeldateien ohne lokale Git-CLI:

1. Im Zielordner auf GitHub „Add file" wählen.
2. „Upload files" anklicken.
3. Datei ziehen/auswählen.
4. Commit-Nachricht setzen.
5. Branch wählen und committen.

Ergebnis: Datei landet ebenfalls versioniert im Repository.

### 3) Datei als Release-Asset veröffentlichen

Nutze das für große Binärdateien (ZIP, EXE, Installer):

- Nicht in Git-Historie, sondern an einer Version (Tag) angehängt
- Für Endnutzer ideal, weil direkt downloadbar

## Wann welches Vorgehen?

- Quellcode/Doku: Repository-Commit
- Große Build-Dateien: Release-Asset
- Pakete (PyPI/npm/GitHub Packages): nur dann „Publish package"

## Häufige Fehler und Lösungen

- Fehler: „Tag existiert nicht"
	- Lösung: Tag lokal erstellen und pushen (`git tag ...`, `git push origin ...`).

- Fehler: ZIP ist zu groß fürs Repository
	- Lösung: Nicht committen, als Release-Asset hochladen.

- Fehler: `gh` meldet Auth-Probleme
	- Lösung: `gh auth login` erneut ausführen und Repo-Rechte prüfen.

- Fehler: Windows-Build läuft unter Linux/macOS nicht
	- Lösung: EXE immer auf Windows bauen (plattformabhängig).

- Fehler: Linux-Artefakt fehlt im Release
	- Lösung: Release-Workflow für den Tag erneut starten (Actions → Release → „Run workflow") oder Linux-Build mit `./build.sh` erstellen, `wotiti_<VERSION>-linux-x64.zip` erzeugen und per `gh release upload` nachreichen.

- Fehler: Falscher Asset-Name im Release
	- Lösung: Einheitliche Namen verwenden (`wotiti_<VERSION>-win-x64.zip`, `wotiti_<VERSION>-linux-x64.zip`, Version mit Unterstrichen) und falsche Assets mit `gh release delete-asset` entfernen.

## Empfohlene Release-Checkliste

1. Tests/Lint laufen sauber (lokal und CI).
2. Version in `pyproject.toml`, `uv.lock`, `src/utils.py` gesetzt; Release-Notizen `.github/release-notes/v<VERSION>.md` angelegt.
3. Linux-Build erstellt und `wotiti_<VERSION>-linux-x64.zip` erzeugt.
4. Windows-Build erstellt und `wotiti_<VERSION>-win-x64.zip` erzeugt.
5. Beide ZIPs getestet (Start, Datenpfade, Assets, Update mit kopiertem `data`-Ordner).
6. Direktlinks auf die ZIPs in `README.md`, `docs/index.md` und `docs/installation/index.md` auf die neue Version gesetzt.
7. Commit + Tag + Push ausgeführt.
8. GitHub Release inkl. beider Assets veröffentlicht.
9. Kurzer Smoke-Test beider Downloads aus dem Release-Tab.
