"""Übertragen-Ansicht: Rundung, Zwischenablage-Text, »übertragen«-Status und
KI-Buchungstext übernehmen (richtiger Tag/richtige DB, Rückgängig)."""

from datetime import date, datetime, timedelta
from tkinter import Tk

import pytest

from db_helper import check_project, get_daily_meta, log_start, log_stop, set_daily_note
from utils import round_transfer_minutes


@pytest.mark.parametrize(
    ("minutes", "step", "mode", "expected"),
    [
        (322, 15, "nearest", 315),
        (323, 15, "nearest", 330),
        (7, 15, "nearest", 15),  # nie auf 0
        (0, 15, "nearest", 0),
        (61, 15, "up", 75),
        (60, 15, "up", 60),
        (207, 6, "nearest", 210),
        (90, 0, "nearest", 90),  # 0 = nicht runden
    ],
)
def test_round_transfer_minutes(minutes, step, mode, expected):
    assert round_transfer_minutes(minutes, step, mode) == expected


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


def _note(app, project, day):
    return get_daily_meta(app.db_conn, app._get_name_silent(), project, day.isoformat())["note"]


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
    assert [r["time"] for r in transfer_rows(app, day)] == ["3,00", "0,25"]


def test_transfer_dialog_marks_all_transferred(app):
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
    app.open_transfer_view(day)  # zweiter Aufruf nutzt dasselbe Fenster
    assert app._transfer_dialog is dlg
    dlg.win.destroy()


def test_ai_apply_keeps_day_when_dialog_navigates_and_undo(app, monkeypatch):
    import transfer_view

    day = date.today() - timedelta(days=1)
    _session(app, "Alpha", day, 9, 0, 10, 0)
    set_daily_note(app.db_conn, app._get_name_silent(), "Alpha", day.isoformat(), "stichpunkt a; b")
    captured = {}
    monkeypatch.setattr(
        transfer_view, "AiTextDialog", lambda _app, _p, _k, _d, on_apply, _parent=None: captured.update(fn=on_apply)
    )
    app.open_transfer_view(day)
    dlg = app._transfer_dialog
    dlg._ai(dlg._rows[0])
    dlg._step(1)  # Nutzer blättert weiter, KI-Dialog noch offen
    captured["fn"]("Buchungstext")
    assert _note(app, "Alpha", day) == "Buchungstext"
    assert _note(app, "Alpha", day + timedelta(days=1)) == ""
    app._undo_last()
    assert _note(app, "Alpha", day) == "stichpunkt a; b"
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
    assert _note(app, "Alpha", day) == ""
