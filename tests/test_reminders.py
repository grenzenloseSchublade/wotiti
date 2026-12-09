"""Erinnerungen: Arbeitstage ohne Eintrag (0 h ohne Abwesenheit = vergessen),
»nicht übertragen«, »kein Timer läuft« und der Link in der Statuszeile."""

from datetime import date, datetime, timedelta
from tkinter import Tk

import pytest

from db_helper import get_first_event_date, log_start, log_stop, set_absence
from month_view import missing_workdays
from utils import is_holiday, target_hours_for

# Mo–Fr 8 h, Wochenende 0; NRW-Feiertage zählen 0.
CFG = {"target_hours": [8, 8, 8, 8, 8, 0, 0], "holiday_country": "DE", "holiday_subdiv": "NW"}
# KW 49/2026: Mo 30.11. – So 06.12.
MON = date(2026, 11, 30)


def _hours(*offsets):
    """Je 8 h an den Tagen ``MON + offset``."""
    return {(MON + timedelta(days=i)).isoformat(): 8.0 for i in offsets}


# ---------------------------------------------------------------------------
# missing_workdays
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("worked", "expected"),
    [
        ((0, 1, 3, 4), [(MON + timedelta(days=2), True)]),  # Mi fehlt mitten in der Woche
        ((1, 2, 3, 4), [(MON, False)]),  # Mo am Rand (evtl. Brückentag/Urlaub)
    ],
)
def test_missing_day_midweek_vs_week_edge(worked, expected):
    assert missing_workdays(_hours(*worked), {}, CFG, MON, MON + timedelta(days=7)) == expected


def test_weekend_holiday_absence_and_today_are_never_missing():
    absences = {(MON + timedelta(days=1)).isoformat(): ("urlaub", 1.0)}
    today = MON + timedelta(days=3)  # Do: Di Urlaub, Mi fehlt, Do = heute
    out = missing_workdays(_hours(0, 4), absences, CFG, MON, today)
    assert out == [(MON + timedelta(days=2), False)]  # Fr liegt nach »heute« → nicht »danach gearbeitet«
    # Feiertag (1. Weihnachtstag, Fr) und Wochenende zählen nicht
    xmas_week = date(2026, 12, 21)
    hours = {(xmas_week + timedelta(days=i)).isoformat(): 8.0 for i in range(4)}
    assert is_holiday(date(2026, 12, 25), country="DE", subdiv="NW")
    assert missing_workdays(hours, {}, CFG, xmas_week, xmas_week + timedelta(days=7)) == []


def test_frei_counts_as_entered_and_days_before_first_entry_are_ignored():
    absences = {(MON + timedelta(days=4)).isoformat(): ("frei", 1.0)}
    first = MON + timedelta(days=2)  # erster Eintrag überhaupt am Mi
    out = missing_workdays(_hours(2, 3), absences, CFG, MON, MON + timedelta(days=7), first_day=first)
    assert out == []  # Mo/Di vor dem ersten Eintrag, Fr = Frei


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


def _session(app, day, h1, m1, h2, m2, project="P"):
    name = app._get_name_silent()
    base = datetime.combine(day, datetime.min.time())
    log_start(project=project, name=name, timestamp=base.replace(hour=h1, minute=m1), conn=app.db_conn)
    log_stop(project=project, name=name, timestamp=base.replace(hour=h2, minute=m2), conn=app.db_conn)


def _gap_setup(app):
    app.config["target_hours"] = [8.0] * 7  # jeder Tag Arbeitstag — unabhängig vom Wochentag
    today = date.today()
    gap = today - timedelta(days=2)
    if is_holiday(gap, country=app.config.get("holiday_country") or "DE", subdiv=app.config.get("holiday_subdiv")):
        pytest.skip("Lücke fällt auf einen Feiertag")
    _session(app, today - timedelta(days=3), 9, 0, 12, 0)
    _session(app, today - timedelta(days=1), 9, 0, 12, 0)
    app._missing_reminded_on = None  # Start-Tick hat ohne Daten schon geprüft
    return app._get_name_silent(), gap


def test_missing_days_reminds_once_per_day_with_link(app, monkeypatch):
    notes = []
    monkeypatch.setattr(app, "_notify", lambda msg, ms=60000, action=None: notes.append((msg, action)))
    name, gap = _gap_setup(app)
    assert get_first_event_date(app.db_conn, name) == date.today() - timedelta(days=3)
    app._remind_missing_days()
    assert len(notes) == 1
    msg, action = notes[0]
    assert f"{gap:%d.%m.}" in msg and "Kein Eintrag" in msg
    assert action is not None and action[0] == "Ansehen"
    app._remind_missing_days()
    assert len(notes) == 1  # einmal pro Tag
    # Link zeigt den Tag in der Tagesliste
    action[1]()
    assert app.date_entry.get() == gap.strftime("%d-%m-%Y")


def test_missing_days_no_reminder_after_absence_or_when_disabled(app, monkeypatch):
    notes = []
    monkeypatch.setattr(app, "_notify", lambda msg, ms=60000, action=None: notes.append(msg))
    name, gap = _gap_setup(app)
    app.config["remind_missing"] = False
    app._remind_missing_days()
    assert notes == []
    app.config["remind_missing"] = True
    set_absence(app.db_conn, name, gap, "krank")
    app._remind_missing_days()
    assert notes == []


def test_remind_transfer_once_per_day(app, monkeypatch):
    if datetime.now().hour < 1:
        pytest.skip("kurz nach Mitternacht keine abgeschlossene Session möglich")
    _session(app, date.today(), 0, 0, 0, 30, project="Alpha")
    notes = []
    monkeypatch.setattr(app, "_notify", lambda msg, ms=60000: notes.append(msg))
    app.config.update(remind_transfer=True, remind_window="00:00-00:01")
    app._remind_transfer()
    assert notes and "nicht übertragen" in notes[0]
    app._remind_transfer()
    assert len(notes) == 1  # nur einmal pro Tag


def test_remind_no_timer_throttled_and_only_when_active(app, monkeypatch):
    import app as app_module

    notes = []
    monkeypatch.setattr(app, "_notify", lambda msg, ms=60000: notes.append(msg))
    monkeypatch.setattr(app_module, "get_idle_seconds", lambda: 5)
    app.config.update(remind_no_timer=True, remind_window="00:00-23:59", target_hours=[24.0] * 7)
    if datetime.now().strftime("%H:%M") >= "23:59" or target_hours_for(date.today(), app.config) == 0:
        pytest.skip("Randzeit/Feiertag")
    app._timer_seen_running_ts = 0
    app._last_no_timer_reminder = 0
    app._remind_no_timer()
    assert len(notes) == 1 and "Kein Timer" in notes[0]
    app._remind_no_timer()
    assert len(notes) == 1  # 30-min-Drossel
    # Nicht am Rechner → keine Erinnerung
    app._last_no_timer_reminder = 0
    monkeypatch.setattr(app_module, "get_idle_seconds", lambda: 600)
    app._remind_no_timer()
    assert len(notes) == 1


def test_status_link_action_and_undo_priority(app):
    calls = []
    app._flash_status("Hinweis", action=("Ansehen", lambda: calls.append("a")))
    assert app._status_undo_link.cget("text") == "Ansehen"
    app._on_status_link()
    assert calls == ["a"] and app._status_undo_link.cget("text") == ""
    app._flash_status("Gelöscht", undo=lambda: calls.append("u") or True)
    # Eine Erinnerung darf ein offenes Rückgängig nicht verdrängen.
    app._notify("Kein Timer läuft.")
    assert app._undo_action is not None and app._undo_action[0] == "Gelöscht"
    assert app._status_undo_link.cget("text") == "Rückgängig (Strg+Z)"
    app._on_status_link()
    assert calls == ["a", "u"]
