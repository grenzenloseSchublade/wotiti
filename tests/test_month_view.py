"""Tests für Monatsübersicht, Soll-Regel für heute, Gleitzeit und die Timer-Kachel."""

from datetime import date, datetime, timedelta
from tkinter import Tk

import pytest

from app import App
from db_helper import log_start, log_stop, set_daily_transferred
from month_view import compute_month, effective_target, gleitzeit_balance, month_weeks
from utils import _validate_config

CFG = {
    "target_hours": [8, 8, 8, 8, 6, 0, 0],
    "holiday_country": "DE",
    "holiday_subdiv": "NW",
    "remind_window": "08:00-18:00",
}
NOON = datetime(2026, 12, 8, 12, 0)  # Dienstag, Arbeitszeitfenster läuft noch
EVENING = datetime(2026, 12, 8, 19, 0)  # nach Feierabend


@pytest.fixture
def app():
    root = Tk()
    instance = App(root)
    yield instance
    root.destroy()


def _session(app, project, day, start_h, hours, name="mv_user"):
    ts = datetime(day.year, day.month, day.day, start_h, 0)
    log_start(project=project, name=name, timestamp=ts, conn=app.db_conn)
    log_stop(project=project, name=name, timestamp=ts + timedelta(hours=hours), conn=app.db_conn)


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
# Config + Einstellungen
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw_date", "raw_hours", "exp_date", "exp_hours"),
    [
        ("2026-10-01", -2.5, "2026-10-01", -2.5),
        ("", 0, "", 0.0),
        ("01.10.2026", 3, "", 3.0),  # nur ISO in der Config
        ("2026-02-30", "7", "", 0.0),
        (None, True, "", 0.0),
        ("2026-10-01", float("nan"), "2026-10-01", 0.0),
        ("2026-10-01", 1e9, "2026-10-01", 0.0),
    ],
)
def test_validate_config_balance_keys(raw_date, raw_hours, exp_date, exp_hours):
    cfg = _validate_config({"balance_start_date": raw_date, "balance_start_hours": raw_hours})
    assert cfg["balance_start_date"] == exp_date
    assert cfg["balance_start_hours"] == exp_hours


def test_validate_config_balance_defaults_when_missing():
    cfg = _validate_config({})
    assert cfg["balance_start_date"] == "" and cfg["balance_start_hours"] == 0.0


@pytest.mark.parametrize(
    ("text", "expected"),
    [("7:30", 7.5), ("-2,5", -2.5), ("+12", 12.0), ("", 0.0), ("-0:45", -0.75), ("40", 40.0), ("x", None)],
)
def test_parse_balance_hours(text, expected):
    from settings_dialog import _parse_balance_hours

    assert _parse_balance_hours(text) == expected


def _rec_entries(win):
    from tkinter import Entry, LabelFrame

    stack = [win]
    while stack:
        w = stack.pop()
        stack.extend(w.winfo_children())
        if isinstance(w, LabelFrame) and w.cget("text") == "Zeiterfassung":
            return [c for c in w.winfo_children() if isinstance(c, Entry)]
    raise AssertionError("Zeiterfassung")


def test_settings_save_gleitzeit(app, monkeypatch):
    from tkinter import messagebox

    from test_transfer_ai_reminders import _click, _settings_win
    from utils import load_config

    warnings = []
    monkeypatch.setattr(messagebox, "showwarning", lambda *a, **k: warnings.append(a))
    app.open_settings()
    win = _settings_win(app)
    start_entry, hours_entry = _rec_entries(win)
    start_entry.insert(0, "01.10.2026")
    hours_entry.delete(0, "end")
    hours_entry.insert(0, "-2,5")
    _click(win, "Speichern")
    assert not warnings
    cfg = load_config()
    assert cfg["balance_start_date"] == "2026-10-01"
    assert cfg["balance_start_hours"] == -2.5

    app.open_settings()
    win = _settings_win(app)
    start_entry, hours_entry = _rec_entries(win)
    assert start_entry.get() == "01.10.2026" and hours_entry.get() == "-2:30"
    start_entry.delete(0, "end")
    start_entry.insert(0, "31.02.2026")
    _click(win, "Speichern")
    assert warnings and warnings[0][0] == "Ungültige Gleitzeit"
    win.destroy()


# ---------------------------------------------------------------------------
# Monatsübersicht (Widget)
# ---------------------------------------------------------------------------


def _prev_month_day(day_of_month):
    today = date.today()
    first = today.replace(day=1)
    prev = first - timedelta(days=1)
    return prev.replace(day=day_of_month)


def test_month_view_grid_footer_and_clicks(app, monkeypatch):
    app.config.update(target_hours=[8.0] * 7, holiday_country="XX", balance_start_date="")
    d10 = _prev_month_day(10)
    _session(app, "A", d10, 9, 2)
    _session(app, "B", d10, 12, 1)
    set_daily_transferred(app.db_conn, "mv_user", "A", d10.strftime("%Y-%m-%d"), True, "2026-01-01")
    app.name_entry.set("mv_user")
    app.master.geometry("900x1000")
    app._show_month_view()
    wv = app.week_view
    assert wv.mode == "month" and app.toggle_view_button.cget("text") == "‹ Tag"
    wv.scroll_back()
    mv = wv.month_view
    assert wv._title_label.cget("text").endswith(str(d10.year))

    def cell_of(d):
        for r, row in enumerate(mv._cell_dates):
            for c, cd in enumerate(row):
                if cd == d:
                    return mv._cells[r][c]
        raise AssertionError(d)

    c10 = cell_of(d10)
    assert c10["num"].cget("text") == "10"
    assert c10["total"].cget("text") == "3:00"  # B offen → kein ✓
    assert "Klick" in c10["tip"]._text
    set_daily_transferred(app.db_conn, "mv_user", "B", d10.strftime("%Y-%m-%d"), True, "2026-01-01")
    wv.refresh()
    assert cell_of(d10)["total"].cget("text") == "3:00 ✓"
    # Alle Tage sind Soll-Tage (8 h, keine Feiertage) → der 11. »fehlt«.
    assert cell_of(_prev_month_day(11))["total"].cget("text") == "fehlt"
    n_days = (date.today().replace(day=1) - timedelta(days=1)).day
    soll = n_days * 8
    assert mv._month_lbl.cget("text") == f"Monat: Ist 3:00 h · Soll {soll}:00 h · "
    assert mv._saldo_lbl.cget("text") == f"Saldo -{soll - 3}:00 h"
    assert mv._gleit_lbl.cget("text") == ""  # Gleitzeit aus
    assert mv._open_lbl.cget("text") == "alles übertragen ✓"
    texts = [w.cget("text") for w in mv._proj_frame.winfo_children()]
    assert texts == ["█ A 2:00", "█ B 1:00"]

    opened = []
    monkeypatch.setattr(app, "open_transfer_view", lambda day=None: opened.append(day))
    app.master.update()
    c10 = cell_of(d10)
    c10["total"].event_generate("<Button-1>")
    assert opened == [d10]

    # KW-Klick → Wochenmodus genau dieser Woche, Datumsfeld wandert mit.
    r = next(i for i, row in enumerate(mv._cell_dates) if d10 in row)
    mv._on_week_click(r)
    assert wv.mode == "week"
    assert wv._week_kw == d10.isocalendar()[1]
    shown = datetime.strptime(app.date_entry.get(), "%d-%m-%Y").date()
    assert shown.isocalendar()[:2] == d10.isocalendar()[:2]
    app._show_day_view()


def test_month_view_forward_clamped_and_gleitzeit(app):
    app.config.update(target_hours=[0.0] * 7, balance_start_date=date.today().strftime("%Y-%m-%d"))
    app.config["balance_start_hours"] = 1.5
    _session(app, "A", date.today(), 0, 0.5) if datetime.now().hour >= 1 else None
    app.name_entry.set("mv_user")
    app._show_month_view()
    wv = app.week_view
    assert wv._btn_forward.cget("state") == "disabled"
    wv.scroll_forward()
    assert wv.month_offset == 0
    ist = 0.5 if datetime.now().hour >= 1 else 0.0
    assert wv.month_view.balance == pytest.approx(1.5 + ist)
    assert "Gleitzeit: +" in wv.month_view._gleit_lbl.cget("text")
    app._show_day_view()


def test_view_menu_has_month_and_day_entries(app):
    menubar = app.master.nametowidget(app.master.cget("menu"))
    view = None
    for i in range(menubar.index("end") + 1):
        if menubar.type(i) == "cascade" and menubar.entrycget(i, "label") == "Ansicht":
            view = app.master.nametowidget(menubar.entrycget(i, "menu"))
    labels = [view.entrycget(i, "label") for i in range(view.index("end") + 1) if view.type(i) == "command"]
    assert {"Wochenansicht", "Monatsübersicht", "Tagesliste"} <= set(labels)
    assert "Timer-Ansicht" not in labels


# ---------------------------------------------------------------------------
# Timer-Kachel
# ---------------------------------------------------------------------------


def test_timer_tile_idle_state_consistent_from_startup(app):
    assert app.timer_time_label.cget("fg") == "#666666"
    assert app.break_time_label.cget("text") == ""  # kein »--:--« im Leerlauf
    app._set_timer_color("idle")
    assert app.timer_time_label.cget("fg") == "#666666"


def test_timer_tile_day_week_line_and_project_tooltip(app):
    today = date.today()
    _session(app, "A", today, 0, 0.5) if datetime.now().hour >= 1 else None
    monday = today - timedelta(days=today.weekday())
    other = monday if today != monday else monday + timedelta(days=1)
    if other > today:
        other = None
    if other is not None:
        _session(app, "B", other, 9, 2)
    app.name_entry.set("mv_user")
    app.project_entry.set("A")
    app.set_today_date()
    app._refresh_duration_display()
    day_h = 0.5 if datetime.now().hour >= 1 else 0.0
    week_h = day_h + (2.0 if other is not None and other != today else 0.0)
    if other == today:
        day_h += 2.0
        week_h = day_h

    def hm(h):
        m = round(h * 60)
        return f"{m // 60}:{m % 60:02d} h"

    assert app.timer_total_label.cget("text") == f"Tag {hm(day_h)} · KW {hm(week_h)}"
    tip = app._timer_total_tip._text
    assert "Projekt »A« gesamt" in tip and "KW" in tip
    # Untertitel: Status + Projekt, ohne Benutzername.
    assert app.timer_subtitle_label.cget("text") == "Leerlauf · A"
    assert "mv_user" not in app.timer_subtitle_label.cget("text")


def test_timer_tile_live_session_counts_and_past_day_subtitle(app):
    app.name_entry.set("mv_user")
    app.project_entry.set("Live")
    app.start_session()
    app.timer_start_time -= 3600
    app._refresh_total_label()
    text = app.timer_total_label.cget("text")
    if datetime.now().hour >= 1:
        assert text.startswith("Tag 1:00 h · KW ") or text.startswith("Tag 1:01 h · KW "), text
    app.stop_session()

    yesterday = date.today() - timedelta(days=1)
    app.set_view_date(yesterday)
    expected = f"{('Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa', 'So')[yesterday.weekday()]} {yesterday:%d.%m.%Y} · Live"
    assert app.timer_subtitle_label.cget("text") == expected


def test_break_total_tooltip_names_viewed_day(app):
    from db_helper import log_break_start, log_break_stop

    yesterday = date.today() - timedelta(days=1)
    ts = datetime(yesterday.year, yesterday.month, yesterday.day, 12, 0)
    _session(app, "A", yesterday, 9, 2)
    log_break_start(project="A", name="mv_user", break_kind="manual", conn=app.db_conn, started_at=ts)
    log_break_stop(project="A", name="mv_user", conn=app.db_conn, ended_at=ts + timedelta(minutes=30))
    app.name_entry.set("mv_user")
    app.project_entry.set("A")
    app.set_view_date(yesterday)
    assert app.break_total_label.cget("text") == "Pause: 00:30:00"
    assert app._break_total_tip._text == f"Pausenzeit am {yesterday:%d.%m.%Y}"
