---
description: "WoTiTi Contributing Guide – So kannst Du zu diesem Open-Source Projekt beitragen."
---

# Contributing Guide

Dieses Dokument beschreibt, wie Du Bug-Reports, Feature-Requests oder Code-Beiträge einreichen kannst. Es gilt der [Code of Conduct](code-of-conduct.md).

---

## Issues und Feature-Requests

1. Prüfe zunächst, ob das Problem oder die Idee bereits als [Issue](https://github.com/grenzenloseSchublade/wotiti/issues) existiert.
2. Falls nicht: [Neues Issue](https://github.com/grenzenloseSchublade/wotiti/issues/new) erstellen.
3. Für offene Fragen oder Brainstorming: [Discussions](https://github.com/grenzenloseSchublade/wotiti/discussions) nutzen.

**Bug-Reports** sollten enthalten: Schritte zum Reproduzieren, erwartetes vs. tatsächliches Verhalten, Umgebung (OS, WoTITI-Version aus Hilfe → Über WoTITI), Fehlermeldung/Logs (`data/wotiti.log`, erreichbar über Einstellungen › Daten › „Log öffnen").

**Feature-Requests** sollten enthalten: Problembeschreibung, vorgeschlagene Lösung, ggf. Alternativen.

---

## Development Setup

```bash
# 1. Repository forken (GitHub UI)
# 2. Fork klonen
git clone https://github.com/Dein-Name/wotiti.git
cd wotiti

# 3. Abhängigkeiten installieren (uv: https://docs.astral.sh/uv/)
pip install uv
uv sync --locked --all-extras   # Extras "dev" (pytest, ruff, pre-commit, pyinstaller) und "stats" (Dashboard)
uv run pre-commit install       # ruff check + ruff format vor jedem Commit

# 4. Branch erstellen
git checkout -b feat/beschreibender-name
```

Unterstützt werden Python 3.10–3.13.

---

## Code-Style

WoTiTi nutzt **Ruff** als Linter und Formatter:

```bash
uv run ruff check .            # Lint
uv run ruff format .           # Format
uv run pytest                  # Tests (Windows)
xvfb-run -a uv run pytest      # Tests unter Linux ohne Bildschirm (wie in der CI)
```

Die Tests öffnen echte Tk-Fenster und brauchen daher ein Display; Konfiguration und Datenbank werden von `tests/conftest.py` automatisch in ein temporäres Verzeichnis umgelenkt.

Konventionen:

- Max. 120 Zeichen Zeilenlänge
- Type Hints und Docstrings bei Funktionen/Klassen
- Neue Features sollten Tests haben
- **Conventional Commits**: `feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:`, `ci:`
- Der Windows-95-Look der Oberfläche ist gewollt — Änderungen bitte im selben Stil

---

## Pull Request Workflow

```bash
# Code schreiben, lokal testen
uv run python src/main.py
uv run ruff check . --fix && uv run ruff format .
uv run pytest

# Commit und Push
git commit -m "feat: Beschreibende Commit-Message"
git push origin feat/beschreibender-name
```

Anschließend Pull Request gegen `main` erstellen. Die CI (`.github/workflows/ci.yml`) prüft `ruff check`, `ruff format --check` und `pytest` unter Python 3.10 und 3.13. Wer die eigene E-Mail-Adresse nicht in öffentlichen Commits haben möchte, nutzt die GitHub-`noreply`-Adresse (`git config user.email`). Vor dem Submit prüfen:

- [ ] Feature funktioniert lokal
- [ ] Keine Linting-Fehler
- [ ] Tests bestanden
- [ ] Commit-Messages sind aussagekräftig

---

## Dokumentation

Markdown-Dateien unter `docs/` bearbeiten. Lokale Vorschau (gleiche Versionen wie `.github/workflows/deploy-docs.yml`):

```bash
uvx --from mkdocs==1.6.1 --with mkdocs-material==9.7.6 mkdocs serve
# → http://127.0.0.1:8000
```

Nach dem Merge in `main` veröffentlicht der Workflow die Seite automatisch auf GitHub Pages.

---

## Release Process (Maintainer)

1. Version in `pyproject.toml` und `APP_VERSION` in `src/utils.py` anheben, `uv lock` ausführen.
2. Release-Notizen als `.github/release-notes/vX.Y.Z.md` anlegen (ohne diese Datei bricht der Workflow ab).
3. Committen, Tag setzen und pushen:

```bash
git tag -a vX.Y.Z -m "Release X.Y.Z"
git push origin main vX.Y.Z
```

Der Tag startet `.github/workflows/release.yml`: Er baut die Windows- und Linux-ZIPs mit `build_windows.ps1` bzw. `build.sh` und legt das GitHub-Release mit den Notizen an. Für einen schon vorhandenen Tag lässt sich der Workflow auch manuell starten (Actions → Release → Run workflow). Lokal bauen geht mit denselben Skripten.
