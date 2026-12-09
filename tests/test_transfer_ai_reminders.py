"""Tests für Übertragen-Ansicht, KI-Assistent, Erinnerungen, Soll/Saldo,
ArbZG-Hinweise, Projekt-Schnellwahl und die neuen Einstellungen."""

import io
import json
import urllib.error
from datetime import date, datetime, timedelta
from tkinter import Tk

import pytest

import ai_assist
import utils
from db_helper import check_project, check_user, get_daily_meta, log_start, log_stop, set_daily_note
from utils import (
    _validate_config,
    arbzg_hints,
    fmt_transfer_duration,
    load_config,
    round_transfer_minutes,
    target_hours_for,
)

# ---------------------------------------------------------------------------
# utils: Rundung, Format, Soll, ArbZG, Config
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("minutes", "step", "mode", "expected"),
    [
        (316, 15, "nearest", 315),
        (323, 15, "nearest", 330),
        (322, 15, "nearest", 315),
        (7, 15, "nearest", 15),  # nie auf 0
        (61, 15, "up", 75),
        (60, 15, "up", 60),
        (207, 6, "nearest", 210),
        (52, 5, "nearest", 50),
        (53, 5, "nearest", 55),
        (90, 0, "nearest", 90),
        (0, 15, "nearest", 0),
    ],
)
def test_round_transfer_minutes(minutes, step, mode, expected):
    assert round_transfer_minutes(minutes, step, mode) == expected


def test_fmt_transfer_duration():
    assert fmt_transfer_duration(90) == "1:30"
    assert fmt_transfer_duration(5) == "0:05"
    assert fmt_transfer_duration(90, "decimal") == "1,50"
    assert fmt_transfer_duration(20, "decimal") == "0,33"


def test_target_hours_for_weekday_and_holiday():
    cfg = {"target_hours": [8, 8, 8, 8, 6, 0, 0], "holiday_country": "DE", "holiday_subdiv": "NW"}
    assert target_hours_for(date(2026, 12, 11), cfg) == 6  # Freitag
    assert target_hours_for(date(2026, 12, 12), cfg) == 0  # Samstag
    if utils._try_import_holidays() is not None:
        assert target_hours_for(date(2026, 12, 25), cfg) == 0  # 1. Weihnachtstag (Fr)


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


def test_validate_config_new_keys():
    cfg = _validate_config(
        {
            **utils.DEFAULT_CONFIG,
            "target_hours": [8, "x", 8],
            "transfer_round_minutes": 7,
            "transfer_round_mode": "down",
            "ai_provider": "gemini",
            "ai_model": "",
            "default_project": "",
            "backup_keep": 0,
        }
    )
    assert cfg["target_hours"] == utils.DEFAULT_TARGET_HOURS
    assert cfg["transfer_round_minutes"] == 0
    assert cfg["transfer_round_mode"] == "nearest"
    assert cfg["ai_provider"] == "anthropic"
    assert cfg["ai_model"] == "claude-haiku-5-5"
    assert cfg["default_project"] == ""  # leer = zuletzt genutztes, bleibt leer
    assert cfg["backup_keep"] == 7


def test_load_config_non_dict_root_falls_back_and_keeps_backup():
    with open(utils.CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(["kaputt"], f)
    cfg = load_config()
    assert cfg["dashboard_port"] == utils.DEFAULT_CONFIG["dashboard_port"]
    import glob

    baks = glob.glob(utils.CONFIG_PATH + ".*.bak")
    assert len(baks) == 1
    with open(baks[0], encoding="utf-8") as f:
        assert json.load(f) == ["kaputt"]


def test_default_user_is_os_login():
    assert utils.DEFAULT_CONFIG["default_user"] == utils._system_user_name()
    assert utils.DEFAULT_CONFIG["idle_timeout_minutes"] == 60


# ---------------------------------------------------------------------------
# ai_assist
# ---------------------------------------------------------------------------


def test_key_roundtrip_and_env_precedence(monkeypatch):
    stored = ai_assist.protect_key("sk-test-123")
    assert stored and "sk-test-123" not in stored
    assert ai_assist.unprotect_key(stored) == "sk-test-123"
    assert ai_assist.unprotect_key("dpapi:kaputt") == ""
    cfg = {"ai_provider": "anthropic", "ai_api_key": stored}
    monkeypatch.delenv("WOTITI_AI_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert ai_assist.resolve_api_key(cfg) == ("sk-test-123", "Einstellungen")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-env")
    assert ai_assist.resolve_api_key(cfg)[0] == "sk-env"
    # Andere Anbieter lesen ANTHROPIC_API_KEY nicht
    assert ai_assist.resolve_api_key({**cfg, "ai_provider": "openai"})[0] == "sk-test-123"
    assert ai_assist.resolve_api_key({**cfg, "ai_provider": "compatible"})[0] == "sk-test-123"


def test_build_request_anthropic_shape():
    url, headers, body = ai_assist.build_request(
        {"ai_provider": "anthropic", "ai_model": "claude-haiku-5-5"}, "Projekt: X", "sk"
    )
    assert url == "https://api.anthropic.com/v1/messages"
    assert headers["x-api-key"] == "sk"
    assert headers["anthropic-version"] == ai_assist.ANTHROPIC_VERSION
    assert body["model"] == "claude-haiku-5-5"
    assert body["messages"] == [{"role": "user", "content": "Projekt: X"}]
    assert body["output_config"] == {"effort": "low"}
    assert "temperature" not in body and "thinking" not in body


def test_build_request_local_without_key():
    url, headers, body = ai_assist.build_request({"ai_provider": "local", "ai_model": ""}, "hi", "")
    assert url == "http://localhost:11434/v1/chat/completions"
    assert "authorization" not in headers
    assert body["messages"][0]["role"] == "system"
    assert body["model"] == ai_assist.DEFAULT_MODELS["local"] == "llama3.2"


def test_user_prompt_contains_no_times_or_name():
    text = ai_assist.build_user_prompt("Bug gefixt", "Website")
    assert text == "Projekt: Website\nStichpunkte:\nBug gefixt"
    assert "Dauer: 1:30" in ai_assist.build_user_prompt("x", "P", "1:30")


def test_parse_response_variants():
    ok = {"content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": " Text "}]}
    assert ai_assist.parse_response("anthropic", ok) == "Text"
    with pytest.raises(ai_assist.AIError, match="abgelehnt"):
        ai_assist.parse_response("anthropic", {"stop_reason": "refusal", "content": []})
    with pytest.raises(ai_assist.AIError, match="Leere"):
        ai_assist.parse_response("openai", {"choices": []})
    assert ai_assist.parse_response("openai", {"choices": [{"message": {"content": "A"}}]}) == "A"


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_complete_success_and_http_error(monkeypatch):
    monkeypatch.delenv("WOTITI_AI_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    cfg = {"ai_provider": "anthropic", "ai_api_key": ai_assist.protect_key("sk")}
    seen = {}

    def opener(req, timeout):
        seen["url"] = req.full_url
        seen["body"] = json.loads(req.data)
        return _Resp(json.dumps({"content": [{"type": "text", "text": "Fertig."}]}).encode())

    assert ai_assist.complete(cfg, "Projekt: P", opener=opener) == "Fertig."
    assert seen["body"]["messages"][0]["content"] == "Projekt: P"

    def failing(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b'{"error":{"message":"bad"}}'))

    with pytest.raises(ai_assist.AIError, match="401.*ungültig"):
        ai_assist.complete(cfg, "x", opener=failing)


def test_complete_requires_key_for_anthropic(monkeypatch):
    monkeypatch.delenv("WOTITI_AI_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ai_assist.AIError, match="Kein API-Schlüssel"):
        ai_assist.complete({"ai_provider": "anthropic", "ai_api_key": ""}, "x", opener=None)


# ---------------------------------------------------------------------------
# App-Integration
# ---------------------------------------------------------------------------


@pytest.fixture
def app():
    from app import App

    root = Tk()
    inst = App(root)
    yield inst
    root.destroy()


def _session(app, project, day, h1, m1, h2, m2, name=None):
    name = name or app._get_name_silent()
    log_start(
        project=project,
        name=name,
        timestamp=datetime.combine(day, datetime.min.time()).replace(hour=h1, minute=m1),
        conn=app.db_conn,
    )
    log_stop(
        project=project,
        name=name,
        timestamp=datetime.combine(day, datetime.min.time()).replace(hour=h2, minute=m2),
        conn=app.db_conn,
    )


def test_transfer_rows_round_and_clip(app):
    from transfer_view import row_clip_text, transfer_rows

    day = date.today() - timedelta(days=1)
    _session(app, "Alpha", day, 9, 0, 12, 7)  # 3:07
    _session(app, "Beta", day, 13, 0, 13, 4)  # 0:04
    set_daily_note(app.db_conn, app._get_name_silent(), "Alpha", day.isoformat(), "Punkt 1\nPunkt 2")
    app.config.update(transfer_round_minutes=15, transfer_round_mode="nearest", transfer_time_format="hm")
    rows = transfer_rows(app, day)
    assert [(r["project"], r["raw_min"], r["time"]) for r in rows] == [("Alpha", 187, "3:00"), ("Beta", 4, "0:15")]
    assert row_clip_text(rows[0]) == "Alpha\t3:00\tPunkt 1; Punkt 2"
    app.config["transfer_time_format"] = "decimal"
    assert transfer_rows(app, day)[0]["time"] == "3,00"


def test_transfer_dialog_marks_transferred(app):
    day = date.today() - timedelta(days=1)
    _session(app, "Alpha", day, 9, 0, 10, 0)
    _session(app, "Beta", day, 10, 0, 11, 0)
    app.open_transfer_view(day)
    dlg = app._transfer_dialog
    assert [r["project"] for r in dlg._rows] == ["Alpha", "Beta"]
    dlg._mark_all()
    name = app._get_name_silent()
    assert get_daily_meta(app.db_conn, name, "Alpha", day.isoformat())["transferred"]
    assert get_daily_meta(app.db_conn, name, "Beta", day.isoformat())["transferred"]
    # Zweiter Aufruf nutzt dasselbe Fenster
    app.open_transfer_view(day)
    assert app._transfer_dialog is dlg
    dlg.win.destroy()


def test_apply_ai_note_with_undo(app):
    day = date.today()
    name = app._get_name_silent()
    check_project(app.db_conn, "Alpha")
    set_daily_note(app.db_conn, name, "Alpha", day.isoformat(), "stichpunkt a; b")
    app._apply_ai_note("Alpha", day, "Ausformulierter Buchungstext.")
    assert get_daily_meta(app.db_conn, name, "Alpha", day.isoformat())["note"] == "Ausformulierter Buchungstext."
    app._undo_last()
    assert get_daily_meta(app.db_conn, name, "Alpha", day.isoformat())["note"] == "stichpunkt a; b"


def test_startup_project_prefers_last_used(app):
    check_project(app.db_conn, "Alpha")
    check_project(app.db_conn, "Beta")
    app.config.update(default_project="", last_project="Beta")
    assert app._startup_project() == "Beta"
    app.config["last_project"] = "Gelöscht"
    assert app._startup_project() in ("1", "Alpha")  # erstes der Liste
    app.config["default_project"] = "Alpha"
    assert app._startup_project() == "Alpha"


def test_start_session_remembers_last_project(app):
    app.name_entry.set("u1")
    app.project_entry.set("Gamma")
    app.start_session()
    assert app.config["last_project"] == "Gamma"
    assert load_config()["last_project"] == "Gamma"
    app.stop_session()


def test_quick_select_project(app):
    check_project(app.db_conn, "Alpha")
    check_project(app.db_conn, "Beta")
    app._refresh_comboboxes(force=True)
    values = list(app.project_entry["values"])
    app._quick_select_project(values.index("Beta") + 1)
    assert app.project_entry.get() == "Beta"
    app._quick_select_project(99)
    assert app.project_entry.get() == "Beta"


def test_quick_select_switches_running_session(app):
    check_project(app.db_conn, "Alpha")
    check_project(app.db_conn, "Beta")
    app.name_entry.set("u2")
    app._refresh_comboboxes(force=True)
    app.project_entry.set("Alpha")
    app.start_session()
    values = list(app.project_entry["values"])
    app._quick_select_project(values.index("Beta") + 1)
    active = [k for k, v in app.session_active.items() if v]
    assert active == [("u2", "Beta")]
    app.stop_session()


def test_remind_transfer_once_per_day(app, monkeypatch):
    if datetime.now().hour < 1:
        pytest.skip("kurz nach Mitternacht keine abgeschlossene Session möglich")
    _session(app, "Alpha", date.today(), 0, 0, 0, 30)
    notes = []
    monkeypatch.setattr(app, "_notify", lambda msg, ms=60000: notes.append(msg))
    app.config.update(remind_transfer=True, remind_window="00:00-00:01")
    app._remind_transfer()
    assert notes and "nicht übertragen" in notes[0]
    app._remind_transfer()
    assert len(notes) == 1  # nur einmal pro Tag


def test_remind_no_timer_respects_conditions(app, monkeypatch):
    import app as app_module

    notes = []
    monkeypatch.setattr(app, "_notify", lambda msg, ms=60000: notes.append(msg))
    monkeypatch.setattr(app_module, "get_idle_seconds", lambda: 5)
    app.config.update(remind_no_timer=True, remind_window="00:00-23:59", target_hours=[24.0] * 7)
    app._timer_seen_running_ts = 0
    app._last_no_timer_reminder = 0
    app._remind_no_timer()
    if datetime.now().strftime("%H:%M") >= "23:59" or target_hours_for(date.today(), app.config) == 0:
        pytest.skip("Randzeit/Feiertag")
    assert len(notes) == 1 and "Kein Timer" in notes[0]
    app._remind_no_timer()
    assert len(notes) == 1  # 30-min-Drossel
    # Nicht am Rechner → keine Erinnerung
    app._last_no_timer_reminder = 0
    monkeypatch.setattr(app_module, "get_idle_seconds", lambda: 600)
    app._remind_no_timer()
    assert len(notes) == 1


def test_notify_keeps_pending_undo(app):
    app._flash_status("Gelöscht", undo=lambda: True)
    app._notify("Kein Timer läuft.")
    assert app._undo_action is not None and app._undo_action[0] == "Gelöscht"


def test_week_view_includes_live_session_and_balance(app):
    from tkinter import Label

    now = datetime.now()
    if now.hour * 3600 + now.minute * 60 < 2 * 3600 + 120:
        pytest.skip("Randzeit: Sitzung »seit 2 h« würde über Mitternacht reichen")
    app.name_entry.set("live_user")
    app.project_entry.set("Live")
    app.start_session()
    app.timer_start_time -= 2 * 3600
    app.config["target_hours"] = [8.0] * 7
    # Arbeitszeitfenster vorbei → heutiges Soll zählt (sonst erst ab 18:00).
    app.config["remind_window"] = "00:00-00:01"
    app._show_week_view()
    texts = [w.cget("text") for w in app.week_view._legend_frame.winfo_children() if isinstance(w, Label)]
    assert any(t.startswith("█ Live 2:0") for t in texts), texts
    summary = " ".join(w.cget("text") for w in reversed(app.week_view._summary_frame.winfo_children()))
    assert summary.startswith("Σ 2:0") and "Soll " in summary and "Saldo -" in summary, summary
    app._show_day_view()
    app.stop_session()


def test_day_list_shows_arbzg_hint(app):
    day = date.today() - timedelta(days=1)
    _session(app, "Alpha", day, 7, 0, 13, 5)
    _session(app, "Alpha", day, 13, 10, 18, 30)
    app.date_entry.delete(0, "end")
    app.date_entry.insert(0, day.strftime("%d-%m-%Y"))
    app._on_date_changed()
    text = app.day_list.get("1.0", "end")
    assert "Hinweis ArbZG" in text and "Pause" in text
    app.config["arbzg_hints"] = False
    app.update_db_content()
    assert "Hinweis ArbZG" not in app.day_list.get("1.0", "end")


# ---------------------------------------------------------------------------
# Einstellungen
# ---------------------------------------------------------------------------


def _settings_win(app):
    from tkinter import Toplevel

    return [w for w in app.master.winfo_children() if isinstance(w, Toplevel) and w.title() == "Einstellungen"][-1]


def _entries(win):
    from tkinter import Entry

    out, stack = [], [win]
    while stack:
        w = stack.pop(0)
        stack.extend(w.winfo_children())
        if isinstance(w, Entry) and w.winfo_class() == "Entry":
            out.append(w)
    return out


def _click(win, label):
    from tkinter import Button

    stack = [win]
    while stack:
        w = stack.pop()
        stack.extend(w.winfo_children())
        if isinstance(w, Button) and w.cget("text") == label:
            w.invoke()
            return
    raise AssertionError(label)


def test_settings_save_target_hours_and_ai_key(app, monkeypatch):
    from tkinter import messagebox

    warnings = []
    monkeypatch.setattr(messagebox, "showwarning", lambda *a, **k: warnings.append(a))
    app.open_settings()
    win = _settings_win(app)
    target_entries = [e for e in _entries(win) if int(e.cget("width")) == 4]
    assert len(target_entries) == 7
    target_entries[0].delete(0, "end")
    target_entries[0].insert(0, "7:30")
    target_entries[4].delete(0, "end")
    target_entries[4].insert(0, "6,5")
    key_entry = next(e for e in _entries(win) if e.cget("show") == "*")
    key_entry.insert(0, "sk-geheim")
    _click(win, "Speichern")
    assert not warnings
    cfg = load_config()
    assert cfg["target_hours"][:5] == [7.5, 8.0, 8.0, 8.0, 6.5]
    assert cfg["ai_api_key"] and "sk-geheim" not in json.dumps(cfg)
    assert ai_assist.unprotect_key(cfg["ai_api_key"]) == "sk-geheim"


def test_settings_rejects_invalid_target(app, monkeypatch):
    from tkinter import messagebox

    warnings = []
    monkeypatch.setattr(messagebox, "showwarning", lambda *a, **k: warnings.append(a))
    app.open_settings()
    win = _settings_win(app)
    target_entries = [e for e in _entries(win) if int(e.cget("width")) == 4]
    target_entries[2].delete(0, "end")
    target_entries[2].insert(0, "acht")
    _click(win, "Speichern")
    assert warnings and warnings[0][0] == "Ungültige Sollzeit"
    assert win.winfo_exists()
    win.destroy()


def test_settings_last_project_label_saves_empty(app, monkeypatch):
    check_user(app.db_conn, "x")
    app.config["default_project"] = "1"
    app.open_settings()
    win = _settings_win(app)
    _click(win, "Speichern")  # Feld zeigt "1" → bleibt "1"
    assert load_config()["default_project"] == "1"
    app.config["default_project"] = ""
    app.open_settings()
    win = _settings_win(app)
    _click(win, "Speichern")  # Feld zeigt "(zuletzt genutztes)" → ""
    assert load_config()["default_project"] == ""


# ---------------------------------------------------------------------------
# Review-Befunde (Regressionen)
# ---------------------------------------------------------------------------


def test_key_only_over_https_except_localhost():
    ai_assist.check_endpoint("https://api.anthropic.com/v1/messages", sends_key=True)
    ai_assist.check_endpoint("http://localhost:11434/v1/chat/completions", sends_key=True)
    ai_assist.check_endpoint("http://192.168.1.5:11434/v1/chat/completions", sends_key=False)
    with pytest.raises(ai_assist.AIError, match="https"):
        ai_assist.check_endpoint("http://example.com/v1/messages", sends_key=True)
    with pytest.raises(ai_assist.AIError, match="Ungültige"):
        ai_assist.check_endpoint("ftp://x", sends_key=False)


def test_redirects_are_refused():
    import urllib.request

    handler = ai_assist._NoRedirect()
    req = urllib.request.Request("https://a.example/v1", headers={"x-api-key": "sk"})
    assert handler.redirect_request(req, None, 307, "", {}, "https://evil.example/") is None


def test_ai_apply_keeps_day_when_dialog_navigates(app, monkeypatch):
    import transfer_view

    day = date.today() - timedelta(days=1)
    _session(app, "Alpha", day, 9, 0, 10, 0)
    captured = {}
    monkeypatch.setattr(
        transfer_view, "AiTextDialog", lambda _app, _p, _k, _d, on_apply, _parent=None: captured.update(fn=on_apply)
    )
    app.open_transfer_view(day)
    dlg = app._transfer_dialog
    dlg._ai(dlg._rows[0])
    dlg._step(1)  # Nutzer blättert weiter, KI-Dialog noch offen
    captured["fn"]("Buchungstext")
    name = app._get_name_silent()
    assert get_daily_meta(app.db_conn, name, "Alpha", day.isoformat())["note"] == "Buchungstext"
    assert get_daily_meta(app.db_conn, name, "Alpha", (day + timedelta(days=1)).isoformat())["note"] == ""
    dlg.win.destroy()


def test_db_switch_closes_transfer_view_and_blocks_stale_ai_apply(app, tmp_path):
    day = date.today() - timedelta(days=1)
    _session(app, "Alpha", day, 9, 0, 10, 0)
    app.open_transfer_view(day)
    win = app._transfer_dialog.win
    old_conn = app.db_conn
    other = tmp_path / "andere.db"
    other.touch()
    assert app._open_database(str(other))
    assert app._transfer_dialog is None and not win.winfo_exists()
    check_project(app.db_conn, "Alpha")
    app._apply_ai_note("Alpha", day, "darf nicht landen", conn=old_conn)
    assert get_daily_meta(app.db_conn, app._get_name_silent(), "Alpha", day.isoformat())["note"] == ""
