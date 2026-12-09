# Contributing to WoTiTi

Danke, dass du zu WoTiTi beitragen moechtest.

Diese Datei ist der GitHub-Einstieg fuer Mitwirkung. Die vollstaendige, detaillierte Anleitung findest du in der Doku:

- Voller Guide: https://grenzenloseSchublade.github.io/wotiti/contributing-guide/

## Verhaltensregeln

Bitte lies und befolge den Code of Conduct:

- [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)

## Wie du beitragen kannst

- Bugs melden: https://github.com/grenzenloseSchublade/wotiti/issues
- Ideen diskutieren: https://github.com/grenzenloseSchublade/wotiti/discussions
- Pull Requests einreichen: https://github.com/grenzenloseSchublade/wotiti/pulls

## Kurzablauf fuer Code-Beitraege

1. Repository forken
2. Branch von `main` erstellen
3. Aenderungen umsetzen
4. Lint und Tests lokal ausfuehren
5. Pull Request erstellen

Beispiel lokal:

```bash
pip install uv
uv sync --locked --all-extras
uv run ruff check .
uv run ruff format .
uv run pytest            # unter Linux ohne Bildschirm: xvfb-run -a uv run pytest
```

Die CI prueft dasselbe (ruff check, ruff format --check, pytest unter Python 3.10 und 3.13).

## Pull Request Erwartungen

- Kleine, fokussierte Aenderungen
- Nachvollziehbare Commit-Nachrichten
- Kurze Beschreibung von Problem, Loesung und Test

Danke fuer deinen Beitrag.
