"""Tests für Monatsübersicht, Soll-Regel für heute, Gleitzeit und die Timer-Kachel."""

from datetime import date, datetime, timedelta
from tkinter import Button, Entry, LabelFrame, Tk, Toplevel, messagebox

import pytest

from app import App
from db_helper import log_break_start, log_break_stop, log_start, log_stop, set_daily_transferred
from month_view import compute_month, effective_target, gleitzeit_balance, month_weeks
from settings_dialog import _parse_balance_hours
from utils import _validate_config, load_config

CFG = {
    "target_hours": [8, 8, 8, 8, 6, 0, 0],
    "holiday_country": "DE",
    "holiday_subdiv": "NW",
    "remind_window": "08:00-18:00",
}
NOON = datetime(2026, 12, 8, 12, 0)  # Dienstag, Arbeitszeitfenster läuft noch
EVENING = datetime(2026, 12, 8, 19, 0)  # nach Feierabend
USER = "mv_user"


@pytest.fixture
def app():
    root = Tk()
    instance = App(root)
    yield instance
    root.destroy()


def _session(app, project, day, start_h, hours):
    ts = datetime(day.year, day.month, day.day, start_h, 0)
    log_start(project=project, name=USER, timestamp=ts, conn=app.db_conn)
    log_stop(project=project, name=USER, timestamp=ts + timedelta(hours=hours), conn=app.db_conn)


# ---------------------------------------------------------------------------
# Reine Rechnung
# ---------------------------------------------------------------------------


def test_effective_target_counts_today_only_after_day_end_or_when_reached():
    today = NOON.date()
    assert effective_target(today, 3.0, CFG, NOON) == 3.0  # mitten am Tag: Soll = Ist → Saldo-Beitrag 0
    assert effective_target(today, 8.0, CFG, NOON) == 8.0  # Soll erreicht → zählt
    assert effective_target(today, 3.0, CFG, EVENING) == 8.0  # nach 18:00 → zählt
    assert effective_target(today - timedelta(days=1), 0.0, CFG, NOON) == 8.0  # Vergangenheit
    assert effective_target(today + timedelta(days=1), 0.0, CFG, NOON) == 0.0  # Zukunft
    # Unlesbares Fenster → Default-Feierabend 18:00
    cfg = {**CFG, "remind_window": "kaputt"}
    assert effective_target(today, 3.0, cfg, datetime(2026, 12, 8, 17, 59)) == 3.0
    assert effective_target(today, 3.0, cfg, datetime(2026, 12, 8, 18, 0)) == 8.0


def test_month_weeks_cover_iso_weeks():
    weeks = month_weeks(2026, 12)
    assert weeks[0][0] == date(2026, 11, 30) and weeks[-1][-1] == date(2027, 1, 3)
    assert len(weeks) == 5 and all(len(w) == 7 for w in weeks)
    assert len(month_weeks(2026, 3)) == 6  # 1.3.2026 ist ein Sonntag
    assert len(month_weeks(2021, 2)) == 4  # Feb 2021: Mo 1. bis So 28.


def _month_fixture():
    hours = {
        "2026-11-30": {"A": 5.0},  # Vormonat: zählt NICHT in den Dezember
        "2026-12-01": {"A": 9.5},
        "2026-12-03": {"A": 8.0, "B": 0.5},
        "2026-12-07": {"A": 4.0},
        "2026-12-08": {"A": 3.0},
    }
    meta = {
        ("A", "2026-12-01"): {"transferred": True},
        ("A", "2026-12-03"): {"transferred": True},
        ("A", "2026-11-30"): {"transferred": False},
    }
    return hours, meta


def test_compute_month_numbers_missing_days_and_transferred():
    hours, meta = _month_fixture()
    stats = compute_month(2026, 12, hours, meta, CFG, NOON)
    days = stats["days"]
    assert days[date(2026, 12, 1)]["transferred"] is True
    assert days[date(2026, 12, 3)]["transferred"] is False  # B offen
    assert days[date(2026, 12, 2)]["missing"] is True
    assert days[date(2026, 12, 4)]["missing"] is True  # Fr, Soll 6
    assert days[date(2026, 12, 5)]["missing"] is False  # Sa, Soll 0
    assert days[date(2026, 12, 8)]["missing"] is False  # heute nie »fehlt«
    assert days[date(2026, 12, 9)]["future"] is True
    assert days[date(2026, 11, 30)]["in_month"] is False
    # Ist 9,5+8,5+4+3 = 25; Soll 8+8+8+6 + 8 (Mo) + 3 (heute mittags = Ist) = 41
    assert stats["ist"] == pytest.approx(25.0)
    assert stats["soll"] == pytest.approx(41.0)
    assert stats["saldo"] == pytest.approx(-16.0)
    assert stats["projects"] == {"A": pytest.approx(24.5), "B": pytest.approx(0.5)}
    assert stats["open"] == 3  # B 03.12., A 07.12., A 08.12.
    kw49, kw50, *rest = stats["weeks"]
    # KW 49 nur mit den Dezember-Tagen: kein Übertrag aus dem 30.11.
    assert (kw49["kw"], kw49["ist"], kw49["soll"], kw49["saldo"]) == (49, 18.0, 30.0, -12.0)
    assert (kw50["ist"], kw50["soll"], kw50["saldo"]) == (7.0, 11.0, -4.0)
    assert all(w["saldo"] is None for w in rest)  # nur Zukunft

    evening = compute_month(2026, 12, hours, meta, CFG, EVENING)
    assert evening["soll"] == pytest.approx(46.0)
    assert evening["saldo"] == pytest.approx(-21.0)


def test_gleitzeit_balance_from_start_date():
    hours, _meta = _month_fixture()
    # 2,5 h Anfangssaldo + (25 − 41) im Dezember bis heute (mittags, heute neutral)
    assert gleitzeit_balance(hours, date(2026, 12, 1), 2.5, CFG, NOON) == pytest.approx(-13.5)
    # Start am 30.11. (Mo, Soll 8, Ist 5): −3 zusätzlich
    assert gleitzeit_balance(hours, date(2026, 11, 30), 2.5, CFG, NOON) == pytest.approx(-16.5)
    # Start heute: mittags trägt der heutige Tag 0 bei → nur Anfangssaldo
    assert gleitzeit_balance(hours, date(2026, 12, 8), -1.0, CFG, NOON) == pytest.approx(-1.0)


# ---------------------------------------------------------------------------
# Gleitzeit-Konfiguration + Einstellungen
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "exp_date", "exp_hours"),
    [
        ({"balance_start_date": "2026-10-01", "balance_start_hours": -2.5}, "2026-10-01", -2.5),
        ({}, "", 0.0),  # fehlt → Gleitzeit aus
        ({"balance_start_date": "01.10.2026", "balance_start_hours": 3}, "", 3.0),  # nur ISO in der Config
        ({"balance_start_date": "2026-02-30", "balance_start_hours": "7"}, "", 0.0),
        ({"balance_start_date": None, "balance_start_hours": True}, "", 0.0),
        ({"balance_start_date": "2026-10-01", "balance_start_hours": float("nan")}, "2026-10-01", 0.0),
    ],
)
def test_validate_config_balance_keys(raw, exp_date, exp_hours):
    cfg = _validate_config(raw)
    assert (cfg["balance_start_date"], cfg["balance_start_hours"]) == (exp_date, exp_hours)


@pytest.mark.parametrize(
    ("text", "expected"),
    [("7:30", 7.5), ("-0:45", -0.75), ("+12", 12.0), ("", 0.0), ("x", None)],
)
def test_parse_balance_hours(text, expected):
    assert _parse_balance_hours(text) == expected


def _open_settings(app):
    """Öffnet die Einstellungen → (Fenster, [Gleitzeit-Start-Entry, Anfangssaldo-Entry])."""
    app.open_settings()
    win = [w for w in app.master.winfo_children() if isinstance(w, Toplevel) and w.title() == "Einstellungen"][-1]
    stack = [win]
    while stack:
        w = stack.pop()
        stack.extend(w.winfo_children())
        if isinstance(w, LabelFrame) and w.cget("text") == "Zeiterfassung":
            return win, [c for c in w.winfo_children() if isinstance(c, Entry)]
    raise AssertionError("Zeiterfassung")


def _save(win):
    stack = [win]
    while stack:
        w = stack.pop()
        stack.extend(w.winfo_children())
        if isinstance(w, Button) and w.cget("text") == "Speichern":
            w.invoke()
            return
    raise AssertionError("Speichern")


def test_settings_save_gleitzeit(app, monkeypatch):
    warnings = []
    monkeypatch.setattr(messagebox, "showwarning", lambda *a, **k: warnings.append(a))
    win, (start_entry, hours_entry) = _open_settings(app)
    start_entry.insert(0, "01.10.2026")
    hours_entry.delete(0, "end")
    hours_entry.insert(0, "-2,5")
    _save(win)
    assert not warnings
    cfg = load_config()
    assert (cfg["balance_start_date"], cfg["balance_start_hours"]) == ("2026-10-01", -2.5)

    win, (start_entry, hours_entry) = _open_settings(app)
    assert start_entry.get() == "01.10.2026" and hours_entry.get() == "-2:30"
    start_entry.delete(0, "end")
    start_entry.insert(0, "31.02.2026")
    _save(win)
    assert warnings and warnings[0][0] == "Ungültige Gleitzeit"
    win.destroy()


# ---------------------------------------------------------------------------
# Monatsübersicht (Widget)
# ---------------------------------------------------------------------------


def _prev_month_day(day_of_month):
    return (date.today().replace(day=1) - timedelta(days=1)).replace(day=day_of_month)


def test_month_view_grid_footer_and_clicks(app, monkeypatch):
    app.config.update(target_hours=[8.0] * 7, holiday_country="XX", balance_start_date="")
    d10 = _prev_month_day(10)
    _session(app, "A", d10, 9, 2)
    _session(app, "B", d10, 12, 1)
    set_daily_transferred(app.db_conn, USER, "A", d10.strftime("%Y-%m-%d"), True, "2026-01-01")
    app.name_entry.set(USER)
    app.master.geometry("900x1000")
    app._show_month_view()
    wv = app.week_view
    wv.scroll_back()
    mv = wv.month_view

    def cell_of(d):
        for r, row in enumerate(mv._cell_dates):
            for c, cd in enumerate(row):
                if cd == d:
                    return mv._cells[r][c]
        raise AssertionError(d)

    assert cell_of(d10)["total"].cget("text") == "3:00"  # B offen → kein ✓
    set_daily_transferred(app.db_conn, USER, "B", d10.strftime("%Y-%m-%d"), True, "2026-01-01")
    wv.refresh()
    assert cell_of(d10)["total"].cget("text") == "3:00 ✓"
    # Alle Tage sind Soll-Tage (8 h, keine Feiertage) → der 11. »fehlt«.
    assert cell_of(_prev_month_day(11))["total"].cget("text") == "fehlt"
    soll = (date.today().replace(day=1) - timedelta(days=1)).day * 8
    assert mv._month_lbl.cget("text") == f"Monat: Ist 3:00 h · Soll {soll}:00 h · "
    assert mv._saldo_lbl.cget("text") == f"Saldo -{soll - 3}:00 h"
    assert mv._gleit_lbl.cget("text") == ""  # Gleitzeit aus
    assert mv._open_lbl.cget("text") == "alles übertragen ✓"
    assert [w.cget("text") for w in mv._proj_frame.winfo_children()] == ["█ A 2:00", "█ B 1:00"]

    # Tages-Klick → Übertragen-Ansicht dieses Tages.
    opened = []
    monkeypatch.setattr(app, "open_transfer_view", lambda day=None: opened.append(day))
    app.master.update()
    cell_of(d10)["total"].event_generate("<Button-1>")
    assert opened == [d10]

    # KW-Klick → Wochenmodus genau dieser Woche, Datumsfeld wandert mit.
    r = next(i for i, row in enumerate(mv._cell_dates) if d10 in row)
    mv._on_week_click(r)
    assert wv.mode == "week"
    assert wv._week_kw == d10.isocalendar()[1]
    shown = datetime.strptime(app.date_entry.get(), "%d-%m-%Y").date()
    assert shown.isocalendar()[:2] == d10.isocalendar()[:2]
    app._show_day_view()


def test_month_view_gleitzeit_spans_months_and_forward_clamped(app):
    """Gleitzeit = Anfangssaldo + Ist − Soll ab Starttag (auch über den angezeigten
    Monat hinaus); › bleibt beim aktuellen Monat stehen."""
    yesterday = date.today() - timedelta(days=1)
    app.config.update(target_hours=[0.0] * 7, balance_start_date=yesterday.strftime("%Y-%m-%d"))
    app.config["balance_start_hours"] = 1.5
    _session(app, "A", yesterday, 9, 0.5)
    app.name_entry.set(USER)
    app._show_month_view()
    wv = app.week_view
    wv.scroll_forward()
    assert wv.month_offset == 0
    assert wv.month_view.balance == pytest.approx(2.0)
    assert "Gleitzeit: +2:00 h" in wv.month_view._gleit_lbl.cget("text")
    app._show_day_view()


# ---------------------------------------------------------------------------
# Timer-Kachel
# ---------------------------------------------------------------------------


def test_timer_tile_day_week_and_break_totals(app):
    """»Tag … · KW …« (alle Projekte, ISO-Woche des angezeigten Tages) und die
    Pausensumme folgen dem Datumsfeld; die laufende Sitzung zählt heute mit."""
    last_mon = date.today() - timedelta(days=date.today().weekday() + 7)
    last_tue = last_mon + timedelta(days=1)
    _session(app, "A", last_mon, 9, 2)
    _session(app, "B", last_tue, 9, 1)
    _session(app, "A", last_mon - timedelta(days=1), 9, 4)  # Sonntag davor: andere KW
    brk = datetime(last_tue.year, last_tue.month, last_tue.day, 12, 0)
    log_break_start(project="B", name=USER, break_kind="manual", conn=app.db_conn, started_at=brk)
    log_break_stop(project="B", name=USER, conn=app.db_conn, ended_at=brk + timedelta(minutes=30))
    app.name_entry.set(USER)
    app.project_entry.set("B")
    app.set_view_date(last_tue)
    assert app.timer_total_label.cget("text") == "Tag 1:00 h · KW 3:00 h"
    assert app.break_total_label.cget("text") == "Pause: 00:30:00"

    if datetime.now().hour < 1:
        return  # Live-Sitzung »seit 1 h« reichte über Mitternacht
    app.set_today_date()
    app.project_entry.set("Live")
    app.start_session()
    app.timer_start_time -= 3600
    app._refresh_total_label()
    text = app.timer_total_label.cget("text")
    assert text.startswith(("Tag 1:00 h · KW ", "Tag 1:01 h · KW ")), text
    app.stop_session()
