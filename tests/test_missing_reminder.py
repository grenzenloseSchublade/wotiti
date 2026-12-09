"""Erinnerung an Arbeitstage ohne Eintrag (0 h ohne Abwesenheit = vergessen)."""

from datetime import date, datetime, timedelta
from tkinter import Tk

import pytest

from db_helper import get_first_event_date, log_start, log_stop, set_absence
from month_view import missing_workdays
from utils import is_holiday

# Mo–Fr 8 h, Wochenende 0; NRW-Feiertage zählen 0.
CFG = {"target_hours": [8, 8, 8, 8, 8, 0, 0], "holiday_country": "DE", "holiday_subdiv": "NW"}
# KW 49/2026: Mo 30.11. – So 06.12.; KW 50: Mo 07.12. – So 13.12.
MON = date(2026, 11, 30)


def _hours(**days):
    """``d0=8`` → {Montag KW 49: 8 h}; Offsets in Tagen ab MON."""
    return {(MON + timedelta(days=int(k[1:]))).isoformat(): v for k, v in days.items()}


def test_midweek_gap_is_flagged_as_forgotten():
    # Mo, Di, Do, Fr gearbeitet, Mi fehlt → mitten in der Woche
    hours = _hours(d0=8, d1=8, d3=8, d4=8)
    out = missing_workdays(hours, {}, CFG, MON, MON + timedelta(days=7))
    assert out == [(MON + timedelta(days=2), True)]


def test_gap_at_week_edge_is_not_midweek():
    # Mo fehlt, Di–Fr gearbeitet → am Rand (evtl. Brückentag/Urlaub)
    hours = _hours(d1=8, d2=8, d3=8, d4=8)
    out = missing_workdays(hours, {}, CFG, MON, MON + timedelta(days=7))
    assert out == [(MON, False)]


def test_weekend_holiday_absence_and_today_are_never_missing():
    hours = _hours(d0=8, d4=8)
    absences = {(MON + timedelta(days=1)).isoformat(): ("urlaub", 1.0)}
    today = MON + timedelta(days=3)  # Do: Di Urlaub, Mi fehlt, Do = heute
    out = missing_workdays(hours, absences, CFG, MON, today)
    assert out == [(MON + timedelta(days=2), False)]  # Fr liegt nach »heute« → nicht »danach gearbeitet«
    # Feiertag (1. Weihnachtstag, Fr) und Wochenende zählen nicht
    xmas_week = date(2026, 12, 21)
    hours = {(xmas_week + timedelta(days=i)).isoformat(): 8.0 for i in range(4)}
    assert is_holiday(date(2026, 12, 25), country="DE", subdiv="NW")
    assert missing_workdays(hours, {}, CFG, xmas_week, xmas_week + timedelta(days=7)) == []


def test_frei_counts_as_entered_and_days_before_first_entry_are_ignored():
    hours = _hours(d2=8, d3=8)
    absences = {(MON + timedelta(days=4)).isoformat(): ("frei", 1.0)}
    first = MON + timedelta(days=2)  # erster Eintrag überhaupt am Mi
    out = missing_workdays(hours, absences, CFG, MON, MON + timedelta(days=7), first_day=first)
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


def _work(app, day, name):
    ts = datetime.combine(day, datetime.min.time())
    log_start(project="P", name=name, timestamp=ts.replace(hour=9), conn=app.db_conn)
    log_stop(project="P", name=name, timestamp=ts.replace(hour=12), conn=app.db_conn)


def _gap_setup(app):
    app.config["target_hours"] = [8.0] * 7  # jeder Tag Arbeitstag — unabhängig vom Wochentag
    name = app._get_name_silent()
    today = date.today()
    gap = today - timedelta(days=2)
    if is_holiday(gap, country=app.config.get("holiday_country") or "DE", subdiv=app.config.get("holiday_subdiv")):
        pytest.skip("Lücke fällt auf einen Feiertag")
    _work(app, today - timedelta(days=3), name)
    _work(app, today - timedelta(days=1), name)
    app._missing_reminded_on = None  # Start-Tick hat ohne Daten schon geprüft
    return name, gap


def test_app_reminds_once_per_day_with_link(app, monkeypatch):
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


def test_app_no_reminder_after_absence_or_when_disabled(app, monkeypatch):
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


def test_status_link_runs_action_and_undo_has_priority(app):
    calls = []
    app._flash_status("Hinweis", action=("Ansehen", lambda: calls.append("a")))
    assert app._status_undo_link.cget("text") == "Ansehen"
    app._on_status_link()
    assert calls == ["a"] and app._status_undo_link.cget("text") == ""
    app._flash_status("Gelöscht", undo=lambda: calls.append("u") or True)
    assert app._status_undo_link.cget("text") == "Rückgängig (Strg+Z)"
    app._on_status_link()
    assert calls == ["a", "u"]


def test_settings_save_keeps_remind_missing(app):
    from utils import DEFAULT_CONFIG, _validate_config

    assert DEFAULT_CONFIG["remind_missing"] is True
    assert _validate_config({**DEFAULT_CONFIG, "remind_missing": "ja"})["remind_missing"] is True
