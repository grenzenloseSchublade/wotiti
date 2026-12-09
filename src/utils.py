from __future__ import annotations

import contextlib
import copy
import glob
import json
import logging
import os
import re
import sqlite3
import sys
from collections.abc import Callable
from datetime import datetime
from functools import lru_cache
from tkinter import Tk, filedialog
from typing import TYPE_CHECKING, TypedDict

from ai_assist import DEFAULT_MODELS as AI_DEFAULT_MODELS
from ai_assist import PROVIDERS as AI_PROVIDERS
from ai_assist import is_local_address

if TYPE_CHECKING:  # nur für Annotations — Laufzeit-Import bleibt lazy
    import polars as pl

logger = logging.getLogger(__name__)

# HINWEIS: polars wird bewusst NICHT auf Modulebene importiert — der Import
# kostet spürbar Startzeit und wird nur von den drei Lese-/Export-Funktionen
# unten gebraucht (Annotations bleiben dank `from __future__ import
# annotations` unausgewertet). Der tkinter-Prozess startet so ohne polars.

APP_VERSION = "2.6.0"
APP_AUTHOR = "grenzenloseSchublade"
APP_LICENSE = "MIT"

# Color schemes
MODERN_COLORS = {
    "background": "#282a36",
    "text": "#f8f8f2",
    "primary": "#6272a4",
    "secondary": "#44475a",
    "accent": "#8be9fd",
}
SYNTHWAVE_COLORS = {
    "background": "#1a1a2e",
    "text": "#e0e0e0",
    "primary": "#e94560",
    "secondary": "#16213e",
    "accent": "#00d4ff",
}

MODERN_SEQUENCE = ["#8be9fd", "#ff79c6", "#f1fa8c", "#50fa7b", "#ffb86c", "#bd93f9", "#ff5555", "#6272a4"]
SYNTHWAVE_SEQUENCE = ["#00d4ff", "#ff00ff", "#ffff00", "#e94560", "#50fa7b", "#bd93f9", "#ff5555", "#ff79c6"]


class _Theme(TypedDict):
    """Farbschema eines Themes: benannte Farben + Sequenz für Diagramme."""

    colors: dict[str, str]
    sequence: list[str]


THEMES: dict[str, _Theme] = {
    "Modern": {"colors": MODERN_COLORS, "sequence": MODERN_SEQUENCE},
    "Synthwave": {"colors": SYNTHWAVE_COLORS, "sequence": SYNTHWAVE_SEQUENCE},
}


def get_theme_colors(theme_name: str | None = None) -> tuple[dict[str, str], list[str]]:
    """Gibt das Farbschema für ein Theme zurück. Fällt auf Modern zurück."""
    if theme_name is None:
        theme_name = load_config().get("theme", "Modern")
    theme = THEMES.get(theme_name, THEMES["Modern"])
    return theme["colors"], theme["sequence"]


# Pfade
if getattr(sys, "frozen", False):
    # PyInstaller frozen EXE: use the directory containing the executable
    BASE_DIR = os.path.dirname(sys.executable)
else:
    BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
PATH_TO_DATA = os.path.join(BASE_DIR, "data")
PATH_TO_SOUNDS = os.path.join(PATH_TO_DATA, "sounds")
PATH_TO_DASHBOARD_DATA = PATH_TO_DATA
DATABASE_PATH = os.path.join(PATH_TO_DATA, "app_database.db")
CONFIG_PATH = os.path.join(PATH_TO_DATA, "config.json")

# Single Source of Truth für die ganzzahligen Pomodoro-Minuten-Felder:
# (min, max, default). Wird sowohl für die Spinbox-Grenzen im Einstellungen-
# Dialog, die Save-Validierung als auch für _validate_config beim Laden genutzt,
# damit UI, Save-Pfad und Loader nicht auseinanderdriften (POM-03/cfg-5).
POMODORO_INT_RANGES = {
    "pomodoro_work_minutes": (1, 240, 25),
    "pomodoro_break_minutes": (1, 60, 5),
    "pomodoro_long_break_minutes": (1, 240, 15),
    "pomodoro_long_break_every": (2, 12, 4),
}


def _system_user_name() -> str:
    """Windows-/OS-Anmeldename als Vorschlag für den Standard-Benutzer."""
    try:
        import getpass  # noqa: PLC0415

        name = (getpass.getuser() or "").strip()
    except Exception:  # noqa: BLE001 — getpass wirft je nach Umgebung KeyError/OSError
        name = ""
    return name or "Benutzer"


# Sollstunden je Wochentag (Mo–So) — Default 40-h-Woche.
DEFAULT_TARGET_HOURS = [8.0, 8.0, 8.0, 8.0, 8.0, 0.0, 0.0]
TRANSFER_ROUND_STEPS = (0, 5, 6, 10, 15, 30)
# KI-Anbieter: siehe ai_assist.PROVIDERS ("anthropic", "openai", "compatible", "local").

DEFAULT_CONFIG = {
    "database_path": DATABASE_PATH,
    "default_user": _system_user_name(),
    # "" = zuletzt genutztes Projekt (``last_project``) beim Start vorwählen.
    "default_project": "",
    "last_project": "",
    "dashboard_port": 8052,
    "theme": "Modern",
    "window_geometry": "",
    "mini_window_position": "",
    "pomodoro_enabled": False,
    "pomodoro_work_minutes": 25,
    "pomodoro_break_minutes": 5,
    "pomodoro_long_break_minutes": 15,
    "pomodoro_long_break_every": 4,
    "pomodoro_auto_break": True,
    "pomodoro_sound_enabled": True,
    "pomodoro_sound_local_path": "sounds/StartupSound.wav",
    "single_instance": True,
    # Automatischer Stopp einer laufenden Session nach so vielen Minuten
    # systemweiter Inaktivität (Maus/Tastatur). 0 deaktiviert die Funktion.
    "idle_timeout_minutes": 60,
    # Maximale Höhe des Notizfelds im Hauptfenster (Zeilen, 1–6). Das Feld
    # wächst mit dem Inhalt von 1 Zeile bis zu dieser Höhe (danach Scrollen).
    # Notizen dürfen eigene Umbrüche enthalten (Shift+Enter, max. 6 Zeilen
    # via clamp_note). Ersetzt das frühere feste "note_field_lines".
    "note_field_max_lines": 4,
    # Wochenend-/Feiertags-Filter für Durchschnitts- und Trend-Statistiken.
    # Summen und Pies bleiben unangetastet.
    "holiday_country": "DE",
    "holiday_subdiv": "NW",
    "exclude_weekends_in_averages": True,
    "include_holidays_in_exclusion": True,
    "count_weekend_work": False,
    # Start/Stop-Liste: False = nach Projekt gruppiert (Default), True = chronologisch.
    "entry_list_chronological": False,
    # Stabile, laufübergreifende Projekt→Farbe-Zuordnung für die Wochenansicht
    # ({Projektname: "#RRGGBB"}). Verhindert, dass Farben je nach Wochen-
    # zusammensetzung springen.
    "project_colors": {},
    # Sollzeit (Stunden) je Wochentag Mo–So; Feiertage zählen als 0.
    "target_hours": list(DEFAULT_TARGET_HOURS),
    # Übertragen-Ansicht: Rundung der Projekt-Tagessumme (0 = keine) und
    # Zeitformat fürs Kopieren ("hm" = 1:30, "decimal" = 1,50).
    "transfer_round_minutes": 0,
    "transfer_round_mode": "nearest",
    "transfer_time_format": "hm",
    # Tages-Backup: Zielordner ("" = <DB-Ordner>/backups) und Anzahl.
    "backup_dir": "",
    "backup_keep": 7,
    # Erinnerungen: kein Timer während der Arbeitszeit / offene Übertragungen.
    "remind_no_timer": True,
    "remind_window": "08:00-18:00",
    "remind_transfer": True,
    # Einmal täglich: vergangene Arbeitstage ohne Eintrag und ohne Abwesenheit melden.
    "remind_missing": True,
    # Passive Arbeitszeitgesetz-Hinweise in der Tagesliste.
    "arbzg_hints": True,
    "arbzg_max_daily_hours": 10,
    "arbzg_rest_hours": 11,
    # Gleitzeit-Saldo in der Monatsübersicht: ab diesem Tag (ISO, "" = aus)
    # mit diesem Anfangssaldo (Stunden, darf negativ sein).
    "balance_start_date": "",
    "balance_start_hours": 0.0,
    # KI-Assistent (optional, opt-in). Schlüssel liegt verschlüsselt (Windows
    # DPAPI, an das Benutzerkonto gebunden) in ``ai_api_key``.
    "ai_enabled": False,
    "ai_provider": "anthropic",
    "ai_base_url": "",
    "ai_model": "claude-haiku-5-5",
    "ai_api_key": "",
    # Schema der Anbieter-Werte: 1 = alt ("openai" hieß »OpenAI-kompatibel /
    # lokal«), 2 = vier Anbieter. load_config setzt fehlend → 1 (Migration).
    "ai_provider_version": 2,
    # 2 = database_path im eigenen data-Ordner wird relativ gespeichert.
    "db_path_version": 2,
}


# ---------------------------------------------------------------------------
# Wochenend-/Feiertags-Helper (für Stats-Filterung)
# ---------------------------------------------------------------------------

_HOLIDAYS_IMPORT_WARNED = False


def _try_import_holidays():
    """Liefert das ``holidays``-Modul oder ``None`` (mit Warnung einmalig)."""
    global _HOLIDAYS_IMPORT_WARNED
    try:
        import holidays as _holidays_mod  # noqa: PLC0415

        return _holidays_mod
    except ImportError:
        if not _HOLIDAYS_IMPORT_WARNED:
            logger.warning("Optionales Paket 'holidays' nicht verfügbar — Feiertags-Filter wird ignoriert.")
            _HOLIDAYS_IMPORT_WARNED = True
        return None


def is_weekend(d) -> bool:
    """True, wenn ``d`` Samstag oder Sonntag ist. ``d`` ist ``date``/``datetime``."""
    try:
        return d.weekday() >= 5
    except AttributeError:
        return False


@lru_cache(maxsize=128)
def _holiday_set_cached(country: str, subdiv: str | None, year: int) -> frozenset:
    mod = _try_import_holidays()
    if mod is None:
        return frozenset()
    try:
        kwargs: dict = {"years": [year]}
        if subdiv:
            kwargs["subdiv"] = subdiv
        h = mod.country_holidays(country, **kwargs)
        return frozenset(h.keys())
    # Bewusste Graceful-Degradation: JEDER Fehler beim Feiertags-Lookup
    # (unbekanntes Land/Subdivision, Lib-Interna) darf die App nie stören —
    # dann gibt es eben keine Feiertagsmarkierung.
    except Exception as e:  # noqa: BLE001
        logger.warning("Feiertags-Lookup für %s/%s/%s fehlgeschlagen: %s", country, subdiv, year, e)
        return frozenset()


def is_holiday(d, country: str = "DE", subdiv: str | None = None) -> bool:
    """True, wenn ``d`` ein Feiertag in ``country``/``subdiv`` ist."""
    # Normalisiere datetime -> date (holidays-Lib liefert date-Keys).
    target = d.date() if hasattr(d, "date") and callable(d.date) else d
    year = getattr(target, "year", None)
    if year is None:
        return False
    holiday_dates = _holiday_set_cached(country or "DE", (subdiv or None), int(year))
    return target in holiday_dates


def is_non_workday(d, *, country: str = "DE", subdiv: str | None = None, include_holidays: bool = True) -> bool:
    """True, wenn ``d`` Wochenende oder (optional) Feiertag ist."""
    return is_weekend(d) or (include_holidays and is_holiday(d, country=country, subdiv=subdiv))


def elapsed_seconds(start: datetime, stop: datetime) -> float:
    """Echt vergangene Sekunden zwischen zwei **naiven Ortszeit**-Zeitstempeln.

    Die DB speichert Wanduhr-Zeit ohne Zeitzone. Naive Subtraktion
    (``stop - start``) ignoriert die Zeitumstellung: 01:30–03:30 am Tag der
    Sommerzeit-Umstellung (Uhr 02→03) dauert real 1 h, am Tag der Rückstellung
    (Uhr 03→02) real 3 h — naiv wären es jeweils 2 h. ``datetime.timestamp()``
    rechnet naive Werte über die lokale Zeitzone in Epoch-Sekunden um
    (mehrdeutige Rückstell-Stunde: erste Variante, ``fold=0``). Fallback auf
    die naive Differenz, falls die Plattform den Wert nicht umrechnen kann
    (Windows: Zeitpunkte vor 1970).
    """
    try:
        return stop.timestamp() - start.timestamp()
    except (OverflowError, OSError, ValueError):
        return (stop - start).total_seconds()


def fmt_hours_hm(hours: float) -> str:
    """Dezimalstunden als **H:MM**-Text (echte Minuten, 60 min = 1 h).

    z. B. 0.92 h → „0:55 h", 5.5 h → „5:30 h". Gemeinsame Formatierung für
    App-Anzeige UND Dashboard — die ins Firmensystem übertragenen Werte sollen
    überall identisch aussehen (keine Dezimal-/H:MM-Mischung).
    """
    total_min = round(hours * 60)
    h, m = divmod(total_min, 60)
    return f"{h}:{m:02d} h"


def round_hours_to_minutes(hours: float) -> float:
    """Dezimalstunden auf ganze Minuten gerundet — exakt wie ``fmt_hours_hm`` anzeigt.

    Summen für den Firmensystem-Abgleich (KW-Report, Wochenansicht) müssen aus
    diesen minutengerundeten Einzelwerten gebildet werden: Summen ungerundeter
    Floats weichen sonst um ±1 min von der Summe der angezeigten H:MM-Zellen ab.
    """
    return round(hours * 60) / 60.0


def prewarm_holiday_cache(country: str = "DE", subdiv: str | None = None) -> None:
    """Wärmt den Feiertags-Cache (aktuelles + vorheriges Jahr) im Hintergrund vor.

    Der erste ``is_holiday``-Aufruf importiert sonst das ``holidays``-Paket und
    baut die Jahres-Map synchron im UI-Thread auf (spürbarer Ruckler beim ersten
    Öffnen der Wochenansicht). Danach sind alle Lookups O(1) im ``lru_cache``.
    """
    import threading  # noqa: PLC0415

    def _warm() -> None:
        year = datetime.now().year
        for y in (year, year - 1):
            _holiday_set_cached(country or "DE", subdiv or None, y)

    threading.Thread(target=_warm, daemon=True, name="holiday-prewarm").start()


def _validate_config(cfg: dict) -> dict:
    """Validiert geladene Konfiguration und ersetzt ungültige Werte durch Defaults.

    Phase 4.6: Schützt vor Tippfehlern in ``config.json`` und vor
    Typ-Drift (z. B. Strings statt Integern bei Pomodoro-Werten).
    """
    out = dict(cfg)
    int_fields = {
        "dashboard_port": (1024, 65535, 8052),
        # Untergrenze 0 = "deaktiviert" (siehe DEFAULT_CONFIG). Ohne Load-Time-
        # Coercion würde ein hand-editierter String/Negativwert beim Start am
        # int()-Aufruf in app.py crashen.
        "idle_timeout_minutes": (0, 1440, 60),
        "note_field_max_lines": (1, 6, 4),
        "backup_keep": (1, 365, 7),
        "arbzg_max_daily_hours": (1, 24, 10),
        "arbzg_rest_hours": (0, 24, 11),
        **POMODORO_INT_RANGES,
    }
    for key, (lo, hi, default) in int_fields.items():
        try:
            v = int(out.get(key, default))
            if not (lo <= v <= hi):
                raise ValueError
            out[key] = v
        except (TypeError, ValueError):
            logger.warning("Config: '%s' ungültig (%r) — verwende Default %s.", key, out.get(key), default)
            out[key] = default
    bool_fields = ["pomodoro_enabled", "pomodoro_auto_break", "pomodoro_sound_enabled", "single_instance"]
    for key in bool_fields:
        if not isinstance(out.get(key), bool):
            out[key] = bool(DEFAULT_CONFIG[key])
    if out.get("theme") not in THEMES:
        out["theme"] = "Modern"
    for key in ("default_user", "pomodoro_sound_local_path"):
        if not isinstance(out.get(key), str) or not out[key].strip():
            out[key] = DEFAULT_CONFIG[key]
    # Leer erlaubt ("" = zuletzt genutztes Projekt / Standard-Backup-Ordner).
    for key in ("default_project", "last_project", "backup_dir", "ai_base_url", "ai_api_key", "remind_window"):
        if not isinstance(out.get(key), str):
            out[key] = DEFAULT_CONFIG[key]
    # Direkt übergebene Dicts ohne Marker gelten ebenfalls als alt.
    if out.get("ai_provider_version") != 2:
        out["ai_provider"] = _migrate_ai_provider(out.get("ai_provider"), out.get("ai_base_url", ""))
        out["ai_provider_version"] = 2
    if out.get("ai_provider") not in AI_PROVIDERS:
        out["ai_provider"] = DEFAULT_CONFIG["ai_provider"]
    if not isinstance(out.get("ai_model"), str) or not out["ai_model"].strip():
        # Leer nur bei »Andere« (kein sinnvoller Standard) — Nutzer trägt es ein.
        out["ai_model"] = AI_DEFAULT_MODELS[out["ai_provider"]]
    if out.get("transfer_round_minutes") not in TRANSFER_ROUND_STEPS:
        out["transfer_round_minutes"] = 0
    if out.get("transfer_round_mode") not in ("nearest", "up"):
        out["transfer_round_mode"] = "nearest"
    if out.get("transfer_time_format") not in ("hm", "decimal"):
        out["transfer_time_format"] = "hm"
    out["target_hours"] = _coerce_target_hours(out.get("target_hours"))
    out["balance_start_date"], out["balance_start_hours"] = _coerce_balance_start(
        out.get("balance_start_date"), out.get("balance_start_hours")
    )
    # database_path ist load-bearing: ein present-but-corrupt Wert (None, "",
    # Nicht-String) würde bis in den DB-Zugriff durchschlagen. Auf nicht-leeren
    # String prüfen, sonst auf den Default zurückfallen.
    if not isinstance(out.get("database_path"), str) or not out["database_path"].strip():
        logger.warning("Config: 'database_path' ungültig (%r) — verwende Default.", out.get("database_path"))
        out["database_path"] = DEFAULT_CONFIG["database_path"]
    out["database_path"] = _resolve_db_path(out["database_path"])
    # Feiertags-/Wochenend-Felder.
    for key in ("holiday_country", "holiday_subdiv"):
        v = out.get(key, DEFAULT_CONFIG[key])
        out[key] = str(v).strip() if isinstance(v, str) else DEFAULT_CONFIG[key]
    for key in (
        "exclude_weekends_in_averages",
        "include_holidays_in_exclusion",
        "count_weekend_work",
        "entry_list_chronological",
        "remind_no_timer",
        "remind_transfer",
        "remind_missing",
        "arbzg_hints",
        "ai_enabled",
    ):
        if not isinstance(out.get(key), bool):
            out[key] = bool(DEFAULT_CONFIG[key])
    return out


def _migrate_ai_provider(provider, base_url) -> str:
    """Alt-Wert ``"openai"`` (= »OpenAI-kompatibel / lokal«) auf die neuen Anbieter abbilden.

    Leere Adresse, localhost oder privates Netz → ``local`` (kein Schlüssel
    nötig, Adresse bleibt), ``api.openai.com`` → ``openai``, sonst
    ``compatible``. Andere Werte bleiben unverändert.
    """
    if provider != "openai":
        return provider
    url = base_url if isinstance(base_url, str) else ""
    if is_local_address(url):
        return "local"
    if "api.openai.com" in url.lower():
        return "openai"
    return "compatible"


def _coerce_balance_start(date_value, hours_value) -> tuple[str, float]:
    """Gleitzeit-Start prüfen: ISO-Datum oder "" (aus); Saldo als endliche Zahl."""
    start = date_value.strip() if isinstance(date_value, str) else ""
    if start:
        try:
            start = datetime.strptime(start, "%Y-%m-%d").strftime("%Y-%m-%d")
        except ValueError:
            logger.warning("Config: 'balance_start_date' ungültig (%r) — Gleitzeit aus.", date_value)
            start = ""
    hours = 0.0
    if isinstance(hours_value, (int, float)) and not isinstance(hours_value, bool):
        if abs(hours_value) <= 10000:  # False auch für inf/NaN
            hours = float(hours_value)
        else:
            logger.warning("Config: 'balance_start_hours' ungültig (%r) — verwende 0.", hours_value)
    elif hours_value is not None:
        logger.warning("Config: 'balance_start_hours' ungültig (%r) — verwende 0.", hours_value)
    return start, hours


def _resolve_db_path(path: str) -> str:
    """Relativer Pfad (so gespeichert, wenn die DB im data-Ordner liegt) → absolut."""
    if os.path.isabs(path):
        return path
    return os.path.normpath(os.path.join(PATH_TO_DATA, path))


def _portable_db_path(path: str) -> str:
    """Liegt die DB im data-Ordner dieser Installation, relativ dazu speichern.

    So zeigt eine mitkopierte config.json nach einem Update (neuer Ordner)
    auf die DB im neuen Ordner statt still auf die im alten.
    """
    try:
        rel = os.path.relpath(os.path.abspath(path), PATH_TO_DATA)
    except ValueError:  # anderes Laufwerk (Windows)
        return path
    if rel == os.curdir or rel.startswith(os.pardir) or os.path.isabs(rel):
        return path
    return rel


def _migrate_legacy_db_path(path: str) -> str:
    """Alt-Config (absoluter Pfad): Standard-DB einer anderen Installation → eigene.

    Bis v2.6.0 stand auch der Standardpfad absolut in der config.json. Wurde
    der data-Ordner beim Update in einen neuen Programmordner kopiert, zeigte
    er weiter auf ``<alter Ordner>/data/app_database.db``. Solche Pfade auf die
    eigene ``data/app_database.db`` umbiegen, sofern diese existiert.
    """
    own = os.path.abspath(DATABASE_PATH)
    full = os.path.abspath(path)
    if os.path.normcase(full) == os.path.normcase(own):
        return own
    parent = os.path.dirname(full)
    if (
        os.path.basename(full).lower() == os.path.basename(own).lower()
        and os.path.basename(parent).lower() == "data"
        and os.path.isfile(own)
    ):
        logger.info("Datenbankpfad einer anderen Installation (%s) → %s", full, own)
        return own
    return path


def _coerce_target_hours(value) -> list[float]:
    """Sollstunden-Liste (7 Werte, 0–24 h) prüfen; sonst Default."""
    try:
        vals = [float(v) for v in value]
        if len(vals) == 7 and all(0 <= v <= 24 for v in vals):
            return vals
    except (TypeError, ValueError):
        pass
    return list(DEFAULT_TARGET_HOURS)


def load_config() -> dict:
    """Lädt die Konfiguration aus config.json oder gibt Defaults zurück."""
    os.makedirs(PATH_TO_DATA, exist_ok=True)
    os.makedirs(PATH_TO_SOUNDS, exist_ok=True)
    if os.path.isfile(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                cfg = json.load(f)
            if not isinstance(cfg, dict):
                raise ValueError("config.json enthält kein JSON-Objekt")
            # Fehlende Schlüssel mit Defaults auffüllen. deepcopy, damit
            # mutable Defaults (project_colors) nie in die zurückgegebene
            # Config aliast werden — sonst vergiften spätere Mutationen
            # (WeekView-Farbzuweisung) DEFAULT_CONFIG prozessweit.
            # Alt-Config ohne Schema-Marker → Anbieter-Migration (_validate_config).
            cfg.setdefault("ai_provider_version", 1)
            cfg.setdefault("db_path_version", 1)
            for key, value in DEFAULT_CONFIG.items():
                cfg.setdefault(key, copy.deepcopy(value))
            out = _validate_config(cfg)
            if out.get("db_path_version") != 2:
                out["database_path"] = _migrate_legacy_db_path(out["database_path"])
                out["db_path_version"] = 2
            return out
        except (json.JSONDecodeError, OSError, ValueError) as e:
            logger.warning("config.json konnte nicht gelesen werden (%s) — Defaults.", e)
            # Kaputte Datei sichern, bevor das nächste save_config sie mit
            # Defaults überschreibt (sonst wären Farben, Pfade, Schlüssel weg).
            # Zeitgestempelt: eine zweite Beschädigung überschreibt die erste Sicherung nicht.
            bak = CONFIG_PATH + datetime.now().strftime(".%Y%m%d-%H%M%S.bak")
            with contextlib.suppress(OSError):
                os.replace(CONFIG_PATH, bak)
                logger.warning("Defekte Konfiguration gesichert als %s", bak)
    return copy.deepcopy(DEFAULT_CONFIG)


def save_config(config: dict) -> None:
    """Speichert die Konfiguration in config.json (atomar via tmp + rename)."""
    os.makedirs(PATH_TO_DATA, exist_ok=True)
    data = dict(config)
    if isinstance(data.get("database_path"), str) and data["database_path"].strip():
        data["database_path"] = _portable_db_path(data["database_path"])
    tmp_path = CONFIG_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=4, ensure_ascii=False)
        f.flush()
        with contextlib.suppress(OSError):
            os.fsync(f.fileno())
    os.replace(tmp_path, CONFIG_PATH)


def clamp_note(text: str, max_words: int = 44, max_lines: int = 6) -> str:
    """Normalisiert eine Notiz: Zeilenumbrüche bleiben erhalten, Whitespace je
    Zeile wird kollabiert, leere Zeilen am Rand entfallen; max. ``max_lines``
    Zeilen und ``max_words`` Wörter gesamt."""
    if not text:
        return ""
    lines = [" ".join(line.split()) for line in text.splitlines()]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    lines = lines[:max_lines]
    budget = max_words
    kept: list[str] = []
    for line in lines:
        words = line.split()
        if words and budget <= 0:
            break
        kept.append(" ".join(words[:budget]))
        budget -= min(len(words), budget)
    while kept and not kept[-1]:
        kept.pop()
    return "\n".join(kept)


def note_word_count(text: str) -> int:
    """Anzahl Wörter einer Notiz (wie ``clamp_note`` zählt)."""
    return len((text or "").split())


# ---------------------------------------------------------------------------
# Tolerante Zeit-/Datumseingabe (Nachtragen/Bearbeiten von Sessions)
# ---------------------------------------------------------------------------
# Muster nach Clockify/Kimai: Nutzer tippen Uhrzeiten so, wie sie sie denken
# („930", „9.30", „9h30", „17") statt exakt HH:MM. Dauerangaben („1h30",
# „1,5h", „90m") stehen für „Start + Dauer".

_RANGE_SPLIT = re.compile(r"\s*(?:-|–|—|bis)\s*")


def parse_clock(text: str) -> tuple[int, int] | None:
    """Uhrzeit tolerant parsen → (Stunde, Minute) oder None.

    Akzeptiert: ``9``, ``09``, ``930``, ``0930``, ``9:30``, ``9.30``,
    ``9,30``, ``9h30``, ``9 Uhr``, ``9:30 Uhr``, ``24:00`` wird abgelehnt.
    """
    raw = (text or "").strip().lower().removesuffix("uhr").strip()
    if not raw:
        return None
    m = re.fullmatch(r"(\d{1,2})\s*[:.,h]\s*(\d{1,2})", raw)
    if m:
        h, mi = int(m.group(1)), int(m.group(2))
        # "9.3" meint 9:30, nicht 9:03 (Dezimal-Schreibweise der Minuten).
        if len(m.group(2)) == 1:
            mi *= 10
    elif re.fullmatch(r"\d{1,2}h?", raw):
        h, mi = int(raw.rstrip("h")), 0
    elif re.fullmatch(r"\d{3,4}", raw):
        h, mi = int(raw[:-2]), int(raw[-2:])
    else:
        return None
    if 0 <= h <= 23 and 0 <= mi <= 59:
        return h, mi
    return None


def parse_duration_minutes(text: str) -> int | None:
    """Dauer tolerant parsen → Minuten oder None.

    Akzeptiert: ``1h30``, ``1h 30m``, ``1h``, ``90m``, ``90 min``, ``1,5h``,
    ``1.5h``, ``+1:30`` (Plus-Präfix erzwingt Dauer statt Uhrzeit), ``+90``.
    Eine nackte Zahl ohne Einheit/Plus ist KEINE Dauer (wäre als Uhrzeit
    mehrdeutig, „130" = 01:30 Uhr).
    """
    raw = (text or "").strip().lower().replace(" ", "")
    if not raw:
        return None
    forced = raw.startswith("+")
    raw = raw.lstrip("+")
    total: float | None = None
    m = re.fullmatch(r"(\d+(?:[.,]\d+)?)h(?:(\d{1,2})(?:m|min)?)?", raw)
    if m:
        total = float(m.group(1).replace(",", ".")) * 60 + (int(m.group(2)) if m.group(2) else 0)
    elif m := re.fullmatch(r"(\d+)(?:m|min)", raw):
        total = int(m.group(1))
    elif forced and (m := re.fullmatch(r"(\d{1,2}):(\d{2})", raw)):
        total = int(m.group(1)) * 60 + int(m.group(2))
    elif forced and (m := re.fullmatch(r"(\d+(?:[.,]\d+)?)", raw)):
        # "+90" = Minuten, "+1,5" = Stunden (Komma/Punkt = Dezimalstunden).
        val = m.group(1)
        total = float(val.replace(",", ".")) * 60 if ("," in val or "." in val) else int(val)
    if total is None or total <= 0 or total > 24 * 60:
        return None
    return int(round(total))


def parse_time_range(text: str) -> tuple[tuple[int, int], tuple[int, int]] | None:
    """Zeitspanne in EINEM Feld parsen: ``9-12:30``, ``9–12.30``, ``9 bis 12``.

    Gibt ((h, m), (h, m)) zurück oder None, wenn ``text`` keine Spanne ist.
    """
    parts = _RANGE_SPLIT.split((text or "").strip(), maxsplit=1)
    if len(parts) != 2:
        return None
    start, end = parse_clock(parts[0]), parse_clock(parts[1])
    if start is None or end is None:
        return None
    return start, end


def parse_ui_date(text: str, today=None):
    """Datum tolerant parsen → ``date`` oder None.

    Akzeptiert ``TT-MM-JJJJ`` (Anzeigeformat), ``TT.MM.JJJJ``, ``TT/MM/JJJJ``,
    zweistellige Jahre (``26.5.26``) und Angaben ohne Jahr (``26.5.`` → das
    laufende Jahr). ISO ``JJJJ-MM-TT`` wird ebenfalls erkannt.
    """
    from datetime import date as _date

    raw = (text or "").strip()
    if not raw:
        return None
    today = today or datetime.today().date()
    y_raw: str | None = "iso"  # ISO-Datum hat immer ein Jahr
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", raw)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    else:
        m = re.fullmatch(r"(\d{1,2})[.\-/](\d{1,2})(?:[.\-/](\d{2}|\d{4})?)?\.?", raw)
        if not m:
            return None
        d, mo = int(m.group(1)), int(m.group(2))
        y_raw = m.group(3)
        y = today.year if not y_raw else (2000 + int(y_raw) if len(y_raw) == 2 else int(y_raw))
    try:
        result = _date(y, mo, d)
    except ValueError:
        return None
    if not y_raw and result > today:
        # „28.12." im Januar meint den vergangenen Dezember, nicht die Zukunft.
        with contextlib.suppress(ValueError):
            result = _date(y - 1, mo, d)
    return result


# ---------------------------------------------------------------------------
# Übertragen ins Firmensystem: Rundung + Format
# ---------------------------------------------------------------------------


def round_transfer_minutes(minutes: int, step: int, mode: str = "nearest") -> int:
    """Rundet eine Projekt-Tagessumme (Minuten) auf ``step`` Minuten.

    Gerundet wird bewusst NUR die Summe je Projekt und Tag (nicht jede
    Einzelsession) — sonst addieren sich Rundungsfehler. ``mode``:
    ``"nearest"`` (kaufmännisch, ab Hälfte auf) oder ``"up"`` (aufrunden).
    Eine Summe > 0 wird nie auf 0 gerundet.
    """
    if step <= 1 or minutes <= 0:
        return max(0, minutes)
    if mode == "up":
        rounded = -(-minutes // step) * step
    else:
        rounded = ((minutes + step // 2) // step) * step if step % 2 == 0 else int(minutes / step + 0.5) * step
    return max(rounded, step)


def fmt_transfer_duration(minutes: int, fmt: str = "hm") -> str:
    """Minuten fürs Firmensystem formatieren: ``1:30`` oder ``1,50``."""
    if fmt == "decimal":
        return f"{minutes / 60:.2f}".replace(".", ",")
    h, m = divmod(max(0, minutes), 60)
    return f"{h}:{m:02d}"


def target_hours_for(d, cfg: dict) -> float:
    """Sollstunden für Tag ``d`` laut Config (Feiertag = 0)."""
    hours = _coerce_target_hours(cfg.get("target_hours"))[d.weekday()]
    if hours and is_holiday(d, country=cfg.get("holiday_country") or "DE", subdiv=cfg.get("holiday_subdiv") or None):
        return 0.0
    return hours


ABSENCE_LABELS = {"urlaub": "Urlaub", "krank": "Krank", "frei": "Frei"}


def effective_day_target(d, cfg: dict, absence=None) -> float:
    """Tagessoll unter Berücksichtigung einer Abwesenheit ``(kind, fraction)``.

    - ``urlaub``/``krank``: Soll sinkt um den Anteil (ganzer Tag → 0, halber → ½).
    - ``frei`` (Gleitzeittag/Überstundenabbau): Soll bleibt — der Saldo sinkt,
      der Tag gilt aber nicht als »fehlt«.
    - Feiertage bleiben Soll 0 (:func:`target_hours_for`).
    """
    target = target_hours_for(d, cfg)
    if absence and target > 0 and absence[0] in ("urlaub", "krank"):
        return target * max(0.0, 1.0 - float(absence[1]))
    return target


def absence_label(absence) -> str:
    """``"Urlaub"`` bzw. ``"½ Urlaub"`` für ``(kind, fraction)``; leer ohne Abwesenheit."""
    if not absence:
        return ""
    label = ABSENCE_LABELS.get(absence[0], absence[0])
    return f"½ {label}" if float(absence[1]) < 1.0 else label


def fmt_days(n: float) -> str:
    """``1 Tag`` / ``2,5 Tage`` / ``½ Tag`` (deutsches Komma)."""
    if n == 0.5:
        return "½ Tag"
    text = f"{n:g}".replace(".", ",")
    return f"{text} Tag" if n == 1 else f"{text} Tage"


# Bundesländer für die Feiertags-Region (Anzeige in den Einstellungen).
DE_SUBDIVISIONS = {
    "BW": "Baden-Württemberg",
    "BY": "Bayern",
    "BE": "Berlin",
    "BB": "Brandenburg",
    "HB": "Bremen",
    "HH": "Hamburg",
    "HE": "Hessen",
    "MV": "Mecklenburg-Vorpommern",
    "NI": "Niedersachsen",
    "NW": "Nordrhein-Westfalen",
    "RP": "Rheinland-Pfalz",
    "SL": "Saarland",
    "SN": "Sachsen",
    "ST": "Sachsen-Anhalt",
    "SH": "Schleswig-Holstein",
    "TH": "Thüringen",
}


def arbzg_hints(
    intervals: list[tuple[datetime, datetime]],
    prev_last_stop: datetime | None = None,
    max_daily_hours: float = 10,
    rest_hours: float = 11,
) -> list[str]:
    """Passive Hinweise nach Arbeitszeitgesetz für EINEN Tag.

    ``intervals``: (Start, Stopp) aller Sessions des Tages (projektübergreifend).
    Prüft: Tageshöchstarbeitszeit (§3), Ruhepausen 30/45 min ab 6/9 h (§4,
    nur Lücken ≥ 15 min zählen) und Ruhezeit zum Vortag (§5). Liefert kurze
    Texte; leere Liste = unauffällig. Keine Rechtsberatung — nur Hinweise.
    """
    ivs = sorted((s, e) for s, e in intervals if s and e and e > s)
    if not ivs:
        return []
    merged: list[list[datetime]] = []
    for s, e in ivs:
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    worked_h = sum(elapsed_seconds(s, e) for s, e in merged) / 3600
    breaks_min = sum(
        gap
        for gap in (elapsed_seconds(merged[i][1], merged[i + 1][0]) / 60 for i in range(len(merged) - 1))
        if gap >= 15
    )
    hints: list[str] = []
    if worked_h > max_daily_hours:
        hints.append(f"über {max_daily_hours:g} h Arbeitszeit")
    need = 45 if worked_h > 9 else 30 if worked_h > 6 else 0
    if need and breaks_min < need:
        hints.append(f"Pause {int(breaks_min)} von {need} min")
    if prev_last_stop is not None and rest_hours > 0:
        # Ruhezeit = Lücke zwischen letztem Arbeitsende und dem ersten Block,
        # der DANACH beginnt. Blöcke, die vor/an ``prev_last_stop`` beginnen
        # (am Anzeigetag zugeschnittene Mitternachts-Session ab 00:00),
        # verlängern das Arbeitsende statt als „Arbeitsbeginn" zu zählen.
        last_end = prev_last_stop
        for s, e in merged:
            if s <= last_end:
                last_end = max(last_end, e)
                continue
            rest = elapsed_seconds(last_end, s) / 3600
            if rest < rest_hours:
                hints.append(f"Ruhezeit {fmt_hours_hm(rest).removesuffix(' h')} < {rest_hours:g} h")
            break
    return hints


def save_to_csv(data: pl.DataFrame, csv_path: str) -> None:
    """Save the DataFrame to a CSV file."""
    import polars as pl  # noqa: PLC0415 — lazy, siehe Modul-Hinweis

    try:
        if isinstance(data, pl.DataFrame):
            data.write_csv(csv_path)
        else:
            logger.error("CSV-Export fehlgeschlagen: Daten sind kein Polars DataFrame.")
            return
        logger.info("Daten gespeichert: %s", csv_path)
    except (OSError, ValueError, TypeError) as e:
        logger.error("CSV-Export fehlgeschlagen: %s", e)


def read_database(
    db_path: str,
    from_date: datetime | None = None,
    to_date: datetime | None = None,
    user: str | None = None,
) -> pl.DataFrame:
    """Liest die Datenbank (events-Schema) und konvertiert Timestamps.

    Optionale Filter (Phase 3.5) reduzieren die übertragene Datenmenge bereits
    in SQL — wichtig bei großen Datenbanken, da das Stats-Dashboard sonst
    bei jedem Refresh die gesamte Tabelle materialisiert. ``from_date`` und
    ``to_date`` werden gegen ``events.timestamp`` geprüft (ISO-Präfix); der
    User-Filter ist eine exakte Namens-Übereinstimmung.
    """
    import polars as pl  # noqa: PLC0415 — lazy, siehe Modul-Hinweis

    try:
        # closing statt Transaktions-Kontext: reine Lese-Verbindung, die beim
        # Verlassen tatsächlich geschlossen werden soll (``with conn`` schließt
        # NICHT, es committet nur).
        with contextlib.closing(sqlite3.connect(db_path)) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='events';")
            if cursor.fetchone() is None:
                return pl.DataFrame()

            base_query = """
                SELECT u.name AS user, e.project, e.event_type, e.timestamp, e.date
                FROM events e
                JOIN users u ON u.id = e.user_id
            """
            clauses: list[str] = []
            params: list = []
            if from_date is not None:
                clauses.append("e.timestamp >= ?")
                params.append(from_date.strftime("%Y-%m-%d %H:%M:%S"))
            if to_date is not None:
                clauses.append("e.timestamp <= ?")
                params.append(to_date.strftime("%Y-%m-%d %H:%M:%S"))
            if user:
                clauses.append("u.name = ?")
                params.append(user)
            if clauses:
                base_query += " WHERE " + " AND ".join(clauses)
            cursor.execute(base_query, params)
            rows = cursor.fetchall()
            columns = [desc[0] for desc in cursor.description]
            combined_data = pl.DataFrame(rows, schema=columns, orient="row")
            if combined_data.is_empty():
                return combined_data

            # Vektorisierte Timestamp-Konvertierung
            formats = [
                "%Y-%m-%d %H:%M:%S",
                "%d-%m-%Y %H:%M:%S",
                "%Y/%m/%d %H:%M:%S",
                "%d/%m/%Y %H:%M:%S",
            ]
            parsed_ts = pl.coalesce(
                [pl.col("timestamp").cast(pl.Utf8).str.strptime(pl.Datetime, fmt, strict=False) for fmt in formats]
            )
            combined_data = combined_data.with_columns(parsed_ts.alias("timestamp"))

            # Füge das Datum als separate Spalte hinzu (YYYY-MM-DD Format)
            combined_data = combined_data.with_columns(pl.col("timestamp").dt.strftime("%Y-%m-%d").alias("date"))

            return combined_data

    except sqlite3.Error as e:
        logger.error("Fehler beim Lesen der Datenbank: %s", e)
        return pl.DataFrame()


def read_break_events(db_path: str) -> pl.DataFrame:
    """Liest die ``break_events``-Tabelle (Pausen/Pomodoro) als DataFrame.

    Spalten: user, project, break_kind, started_at (Datetime), ended_at,
    duration_seconds, is_auto, pomodoro_cycle. Leere/fehlende Tabelle → leerer
    DataFrame. ``started_at`` wird in ein Datetime + ``date`` (YYYY-MM-DD) konvertiert.
    """
    import polars as pl  # noqa: PLC0415 — lazy, siehe Modul-Hinweis

    try:
        # Lese-Verbindung: siehe read_database — closing schließt wirklich.
        with contextlib.closing(sqlite3.connect(db_path)) as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='break_events';")
            if cursor.fetchone() is None:
                return pl.DataFrame()
            cursor.execute(
                """
                SELECT u.name AS user, b.project, b.break_kind, b.started_at, b.ended_at,
                       b.duration_seconds, b.is_auto, b.pomodoro_cycle
                FROM break_events b
                JOIN users u ON u.id = b.user_id
                """
            )
            rows = cursor.fetchall()
            columns = [desc[0] for desc in cursor.description]
            data = pl.DataFrame(rows, schema=columns, orient="row")
            if data.is_empty():
                return data
            started = pl.col("started_at").cast(pl.Utf8).str.strptime(pl.Datetime, "%Y-%m-%d %H:%M:%S", strict=False)
            data = data.with_columns(started.alias("started_at"))
            data = data.with_columns(pl.col("started_at").dt.strftime("%Y-%m-%d").alias("date"))
            return data
    except sqlite3.Error as e:
        logger.error("Fehler beim Lesen der break_events: %s", e)
        return pl.DataFrame()


def read_parameters(file_path: str) -> dict:
    """Reads parameters from a JSON file."""
    try:
        with open(file_path, encoding="utf-8") as file:
            return json.load(file)
    except (OSError, json.JSONDecodeError) as e:
        logger.error("Parameter-Datei konnte nicht gelesen werden: %s", e)
        return {}


def browse_directory(parent=None) -> str:
    """Browses for a directory using a Tkinter dialog.

    Wenn ``parent`` gegeben ist, wird der Dialog *modal* und zuverlässig in den
    Vordergrund gebracht (Topmost-Toggle). Andernfalls wird ein temporärer
    Hidden-Root erstellt.
    """
    if parent is not None:
        try:
            parent.attributes("-topmost", True)
            parent.lift()
            parent.focus_force()
            parent.update_idletasks()
            directory = filedialog.askdirectory(parent=parent, initialdir=PATH_TO_DASHBOARD_DATA)
        finally:
            with contextlib.suppress(Exception):
                parent.attributes("-topmost", False)
        return directory
    root = Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    root.lift()
    root.focus_force()
    root.update_idletasks()
    directory = filedialog.askdirectory(parent=root, initialdir=PATH_TO_DASHBOARD_DATA)
    root.destroy()
    return directory


def get_app_database_path(directory: str = PATH_TO_DATA) -> str | None:
    """Returns the app_database.db path if it exists in the directory."""
    db_path = os.path.join(directory, "app_database.db")
    return db_path if os.path.isfile(db_path) else None


def find_latest_example_dataset(
    directory: str = PATH_TO_DATA, update_progress: Callable | None = None
) -> tuple[str | None, str | None]:
    """Finds the newest example dataset (beispieldaten.db + parameter*.json) recursively."""
    if update_progress:
        update_progress(20, "Searching for example datasets...")

    db_candidates = glob.glob(os.path.join(directory, "**", "beispieldaten.db"), recursive=True)
    if not db_candidates:
        return None, None

    newest = None
    newest_mtime = -1
    newest_param = None

    for db_path in db_candidates:
        db_dir = os.path.dirname(db_path)
        param_candidates = glob.glob(os.path.join(db_dir, "parameter*.json"))
        if not param_candidates:
            continue
        db_mtime = os.path.getmtime(db_path)
        if db_mtime > newest_mtime:
            newest = db_path
            newest_mtime = db_mtime
            newest_param = max(param_candidates, key=os.path.getmtime)

    return newest, newest_param


# ---------------------------------------------------------------------------
# Autostart mit Windows (HKCU\...\Run — kein Admin nötig)
# ---------------------------------------------------------------------------

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_VALUE = "WoTITI"


def autostart_supported() -> bool:
    return sys.platform.startswith("win")


def _autostart_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    exe = sys.executable
    pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    main = os.path.join(os.path.dirname(os.path.abspath(__file__)), "main.py")
    return f'"{pyw if os.path.isfile(pyw) else exe}" "{main}"'


def _read_autostart() -> str | None:
    """Eingetragener Autostart-Befehl oder None."""
    if not autostart_supported():
        return None
    import winreg  # noqa: PLC0415

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, _RUN_VALUE)
            return str(value)
    except OSError:
        return None


def get_autostart() -> bool:
    return _read_autostart() is not None


def _command_target(command: str) -> str:
    """Programmpfad aus einem Autostart-Befehl (erstes, ggf. gequotetes Token)."""
    command = command.strip()
    if command.startswith('"'):
        return command[1:].split('"', 1)[0]
    return command.split(" ", 1)[0]


def autostart_needs_update(current: str | None, wanted: str, frozen: bool) -> bool:
    """Soll ein vorhandener Autostart-Eintrag auf diese Installation zeigen?

    Ja, wenn das eingetragene Programm fehlt (alter Ordner gelöscht) oder wenn
    beide Seiten die EXE sind (Update in neuen Ordner: die zuletzt gestartete
    EXE gewinnt). Ein Start aus dem Quellcode übernimmt keinen EXE-Eintrag.
    """
    if not current or current == wanted:
        return False
    target = _command_target(current)
    if not os.path.isfile(target):
        return True
    return frozen and os.path.basename(target).lower() == "wotiti.exe"


def refresh_autostart() -> None:
    """Vorhandenen Autostart-Eintrag nach einem Update auf diese EXE umstellen."""
    current = _read_autostart()
    wanted = _autostart_command()
    if autostart_needs_update(current, wanted, getattr(sys, "frozen", False)):
        logger.info("Autostart zeigte auf %s — umgestellt.", current)
        set_autostart(True)


def set_autostart(enabled: bool) -> bool:
    """Trägt WoTITI in den Benutzer-Autostart ein bzw. aus. True bei Erfolg."""
    if not autostart_supported():
        return False
    import winreg  # noqa: PLC0415

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, _RUN_VALUE, 0, winreg.REG_SZ, _autostart_command())
            else:
                with contextlib.suppress(FileNotFoundError):
                    winreg.DeleteValue(key, _RUN_VALUE)
        return True
    except OSError as e:
        logger.warning("Autostart konnte nicht geändert werden: %s", e)
        return False


def open_path(path: str) -> None:
    """Ordner/Datei mit dem System-Standardprogramm öffnen."""
    import subprocess  # noqa: PLC0415

    if sys.platform.startswith("win"):
        os.startfile(path)  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])
