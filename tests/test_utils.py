"""Tests für utils.py: Config-Validierung/-Laden, Arbeitstag-/Feiertagslogik, Notiz-Begrenzung, ArbZG-Hinweise."""

import glob
import json
import os
import sys
from datetime import date, datetime

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

import utils
from utils import DEFAULT_CONFIG, _validate_config, arbzg_hints, clamp_note, is_holiday, is_non_workday, load_config

# --- Config -------------------------------------------------------------------


def test_validate_config_repairs_corrupt_values():
    """Hand-editierte config.json: ungültige Werte fallen auf Defaults zurück,
    gültige Zahl-Strings werden koerziert — nichts davon darf den Start crashen."""
    assert _validate_config({"note_field_max_lines": "abc"})["note_field_max_lines"] == 4
    assert _validate_config({"note_field_max_lines": 9})["note_field_max_lines"] == 4
    assert _validate_config({"note_field_max_lines": 0})["note_field_max_lines"] == 4
    assert _validate_config({"note_field_max_lines": 3})["note_field_max_lines"] == 3
    assert _validate_config({"note_field_max_lines": "5"})["note_field_max_lines"] == 5

    out = _validate_config({"single_instance": "ja", "database_path": None, "idle_timeout_minutes": -5})
    assert out["single_instance"] is DEFAULT_CONFIG["single_instance"]
    assert out["database_path"] == DEFAULT_CONFIG["database_path"]
    assert out["idle_timeout_minutes"] == 60

    out = _validate_config(
        {
            **DEFAULT_CONFIG,
            "target_hours": [8, "x", 8],
            "transfer_round_minutes": 7,
            "transfer_round_mode": "down",
            "backup_keep": 0,
        }
    )
    assert out["target_hours"] == utils.DEFAULT_TARGET_HOURS
    assert out["transfer_round_minutes"] == 0
    assert out["transfer_round_mode"] == "nearest"
    assert out["backup_keep"] == 7


def test_load_config_does_not_alias_default(tmp_path, monkeypatch):
    """Fehlender Schlüssel bzw. fehlende Datei → Kopie des Defaults, kein Alias.

    Regression: ``setdefault(key, value)`` reichte das mutable Default-Dict
    ``project_colors`` durch — die Farbzuweisung der Wochenansicht vergiftete
    damit DEFAULT_CONFIG prozessweit.
    """
    cfg_path = tmp_path / "cfg_ohne_farben.json"
    cfg_path.write_text(json.dumps({"default_user": "X"}), encoding="utf-8")
    for path in (cfg_path, tmp_path / "gibts_nicht.json"):
        monkeypatch.setattr(utils, "CONFIG_PATH", str(path))
        utils.load_config()["project_colors"]["ProjektX"] = "#123456"
        assert DEFAULT_CONFIG["project_colors"] == {}
        assert "ProjektX" not in utils.load_config()["project_colors"]


def test_load_config_non_dict_root_falls_back_and_keeps_backup():
    with open(utils.CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(["kaputt"], f)
    cfg = load_config()
    assert cfg["dashboard_port"] == utils.DEFAULT_CONFIG["dashboard_port"]
    baks = glob.glob(utils.CONFIG_PATH + ".*.bak")
    assert len(baks) == 1
    with open(baks[0], encoding="utf-8") as f:
        assert json.load(f) == ["kaputt"]


# --- Arbeitstage / Feiertage --------------------------------------------------


def test_is_holiday_country_and_subdiv():
    assert is_holiday(date(2024, 10, 3), country="DE", subdiv="") is True  # Tag der Dt. Einheit
    # Fronleichnam 2024: Feiertag in Baden-Württemberg, nicht in Hamburg.
    assert is_holiday(date(2024, 5, 30), country="DE", subdiv="BW") is True
    assert is_holiday(date(2024, 5, 30), country="DE", subdiv="HH") is False


def test_is_non_workday_combinations():
    sat, sun, mon, unification = date(2024, 1, 6), date(2024, 1, 7), date(2024, 1, 8), date(2024, 10, 3)
    assert is_non_workday(sat, country="DE", subdiv="", include_holidays=True) is True
    assert is_non_workday(sun, country="DE", subdiv="", include_holidays=False) is True
    assert is_non_workday(unification, country="DE", subdiv="", include_holidays=True) is True
    assert is_non_workday(mon, country="DE", subdiv="", include_holidays=True) is False
    assert is_non_workday(unification, country="DE", subdiv="", include_holidays=False) is False


def test_holidays_import_failure_fallback(monkeypatch):
    """Ohne holidays-Modul liefert is_holiday False statt zu crashen."""
    utils._holiday_set_cached.cache_clear()  # sonst greift die Memoization
    monkeypatch.setattr(utils, "_try_import_holidays", lambda: None)
    try:
        assert is_holiday(date(2024, 10, 3), country="DE", subdiv="") is False
    finally:
        utils._holiday_set_cached.cache_clear()


# --- Notizen ------------------------------------------------------------------


def test_clamp_note_limits_words_and_lines():
    """clamp_note: max. 44 Wörter über alle Zeilen, max. 6 Zeilen, Whitespace je
    Zeile kollabiert, Randleerzeilen getrimmt, innere Leerzeilen bleiben."""
    assert clamp_note("") == ""
    assert clamp_note("a\n  b\t c") == "a\nb c"
    assert clamp_note("\n erste  Zeile \n\n zweite \n") == "erste Zeile\n\nzweite"
    assert clamp_note("\n".join(f"z{i}" for i in range(10))) == "\n".join(f"z{i}" for i in range(6))

    words = [f"w{i}" for i in range(60)]
    assert clamp_note(" ".join(words)).split() == words[:44]
    two_lines = " ".join(f"a{i}" for i in range(30)) + "\n" + " ".join(f"b{i}" for i in range(30))
    out = clamp_note(two_lines)
    assert len(out.split()) == 44
    assert out.splitlines()[1].split() == [f"b{i}" for i in range(14)]


# --- Arbeitszeitgesetz-Hinweise ----------------------------------------------


def test_arbzg_hints_flags_long_day_missing_break_and_short_rest():
    d = datetime(2026, 1, 5)
    ivs = [(d.replace(hour=8), d.replace(hour=12)), (d.replace(hour=12, minute=10), d.replace(hour=19))]
    hints = arbzg_hints(ivs, prev_last_stop=datetime(2026, 1, 4, 23, 0))
    assert any("über 10 h" in h for h in hints)
    assert any("Pause 0 von 45" in h for h in hints)  # 10-min-Lücke zählt nicht
    assert any("Ruhezeit" in h for h in hints)


def test_arbzg_hints_quiet_for_normal_day():
    d = datetime(2026, 1, 5)
    ivs = [(d.replace(hour=8), d.replace(hour=12)), (d.replace(hour=12, minute=30), d.replace(hour=16, minute=30))]
    assert arbzg_hints(ivs, prev_last_stop=datetime(2026, 1, 4, 17)) == []
    # 6:00 h genau: noch keine Pausenpflicht
    assert arbzg_hints([(d.replace(hour=8), d.replace(hour=14))]) == []


def test_arbzg_rest_counts_from_end_of_midnight_carry_over():
    """Ragt Arbeit aus dem Vortag herein (Block ab 00:00 = prev_last_stop),
    zählt die Ruhezeit ab dem Ende dieses Blocks — auch wenn eine direkt
    anschließende Session ihn verlängert."""
    d = datetime(2026, 1, 5)
    ivs = [(d, d.replace(hour=2)), (d.replace(hour=2), d.replace(hour=5)), (d.replace(hour=9), d.replace(hour=10))]
    assert any("Ruhezeit 4:00 < 11 h" in h for h in arbzg_hints(ivs, prev_last_stop=d))
