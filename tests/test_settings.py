"""Einstellungen und Projektwahl: ArbZG-Schalter, zuletzt genutztes Projekt,
Schnellwahl Strg+1..9, Sollzeiten und Projekt-Vorgabe im Einstellungsdialog."""

from datetime import date, datetime, timedelta
from tkinter import Tk

import pytest

from db_helper import check_project, check_user, log_start, log_stop
from utils import load_config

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


def _session(app, project, day, h1, m1, h2, m2):
    name = app._get_name_silent()
    base = datetime.combine(day, datetime.min.time())
    log_start(project=project, name=name, timestamp=base.replace(hour=h1, minute=m1), conn=app.db_conn)
    log_stop(project=project, name=name, timestamp=base.replace(hour=h2, minute=m2), conn=app.db_conn)


def test_day_list_arbzg_hint_can_be_disabled(app):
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


def test_last_used_project_is_remembered_and_preferred(app):
    check_project(app.db_conn, "Alpha")
    check_project(app.db_conn, "Beta")
    app.config["default_project"] = ""
    app.name_entry.set("u1")
    app.project_entry.set("Beta")
    app.start_session()
    app.stop_session()
    assert load_config()["last_project"] == "Beta"
    assert app._startup_project() == "Beta"
    app.config["last_project"] = "Gelöscht"
    assert app._startup_project() in ("1", "Alpha")  # erstes der Liste
    app.config["default_project"] = "Alpha"  # feste Vorgabe schlägt zuletzt genutztes
    assert app._startup_project() == "Alpha"


def test_quick_select_switches_running_session(app):
    check_project(app.db_conn, "Alpha")
    check_project(app.db_conn, "Beta")
    app.name_entry.set("u2")
    app._refresh_comboboxes(force=True)
    values = list(app.project_entry["values"])
    app._quick_select_project(values.index("Alpha") + 1)  # im Leerlauf: nur auswählen
    assert app.project_entry.get() == "Alpha"
    app.start_session()
    app._quick_select_project(99)  # außerhalb der Liste → nichts
    assert app.project_entry.get() == "Alpha"
    app._quick_select_project(values.index("Beta") + 1)
    assert app.project_entry.get() == "Beta"
    assert [k for k, v in app.session_active.items() if v] == [("u2", "Beta")]
    app.stop_session()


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


def test_settings_target_hours_parsed_and_invalid_rejected(app, monkeypatch):
    from tkinter import messagebox

    warnings = []
    monkeypatch.setattr(messagebox, "showwarning", lambda *a, **k: warnings.append(a))

    def target_entries():
        app.open_settings()
        win = _settings_win(app)
        entries = [e for e in _entries(win) if int(e.cget("width")) == 4]
        assert len(entries) == 7
        return win, entries

    win, entries = target_entries()
    entries[0].delete(0, "end")
    entries[0].insert(0, "7:30")
    entries[4].delete(0, "end")
    entries[4].insert(0, "6,5")
    _click(win, "Speichern")
    assert not warnings
    assert load_config()["target_hours"][:5] == [7.5, 8.0, 8.0, 8.0, 6.5]

    win, entries = target_entries()
    entries[2].delete(0, "end")
    entries[2].insert(0, "acht")
    _click(win, "Speichern")
    assert warnings and warnings[0][0] == "Ungültige Sollzeit"
    assert win.winfo_exists()  # Fenster bleibt offen
    win.destroy()


def test_settings_last_project_label_saves_empty(app):
    check_user(app.db_conn, "x")
    app.config["default_project"] = "1"
    app.open_settings()
    _click(_settings_win(app), "Speichern")  # Feld zeigt "1" → bleibt "1"
    assert load_config()["default_project"] == "1"
    app.config["default_project"] = ""
    app.open_settings()
    _click(_settings_win(app), "Speichern")  # Feld zeigt "(zuletzt genutztes)" → ""
    assert load_config()["default_project"] == ""
