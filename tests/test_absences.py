"""Abwesenheiten (Urlaub/Krank/Frei): DB, Soll-Regel, Monat/Woche, Prognose, Dialog, Menüs."""

import sqlite3
from datetime import date, datetime, timedelta
from tkinter import Menu, Tk
from types import SimpleNamespace

import pytest

import absence_dialog
import forecast
import utils
from app import App
from db_helper import (
    create_connection,
    create_main_table,
    delete_absence,
    get_absences_for_range,
    log_start,
    log_stop,
    replace_absences,
    set_absence,
)
from month_view import compute_month, gleitzeit_balance
from utils import absence_label, effective_day_target, fmt_days

CFG = {
    "target_hours": [8, 8, 8, 8, 6, 0, 0],
    "holiday_country": "DE",
    "holiday_subdiv": "NW",
    "remind_window": "08:00-18:00",
}
NOON = datetime(2026, 12, 8, 12, 0)  # Dienstag
USER = "abs_user"


@pytest.fixture
def conn(tmp_path):
    c = create_connection(str(tmp_path / "abs.db"))
    create_main_table(c)
    yield c
    c.close()


@pytest.fixture
def app():
    root = Tk()
    inst = App(root)
    inst.name_entry.set(USER)
    yield inst
    root.destroy()


def _session(app, project, day, start_h, hours):
    ts = datetime(day.year, day.month, day.day, start_h, 0)
    log_start(project=project, name=USER, timestamp=ts, conn=app.db_conn)
    log_stop(project=project, name=USER, timestamp=ts + timedelta(hours=hours), conn=app.db_conn)


# ---------------------------------------------------------------------------
# DB
# ---------------------------------------------------------------------------


def test_db_helpers_set_overwrite_delete_and_range(conn):
    assert set_absence(conn, USER, "2026-12-01", "urlaub")
    assert set_absence(conn, USER, date(2026, 12, 2), "krank", 0.5, "Arzt")
    assert set_absence(conn, "andere", "2026-12-01", "frei")
    got = get_absences_for_range(conn, USER, date(2026, 12, 1), date(2026, 12, 31))
    assert got == {"2026-12-01": ("urlaub", 1.0), "2026-12-02": ("krank", 0.5)}
    assert get_absences_for_range(conn, USER, "2026-12-02", "2026-12-02", with_note=True) == {
        "2026-12-02": ("krank", 0.5, "Arzt")
    }
    # UNIQUE(user, date): überschreiben statt doppelt
    assert set_absence(conn, USER, "2026-12-01", "frei", 0.5)
    assert get_absences_for_range(conn, USER, "2026-12-01", "2026-12-01") == {"2026-12-01": ("frei", 0.5)}
    assert conn.execute("SELECT COUNT(*) FROM absences").fetchone()[0] == 3
    assert delete_absence(conn, USER, "2026-12-01")
    assert "2026-12-01" not in get_absences_for_range(conn, USER, "2026-12-01", "2026-12-31")
    # Ungültige Werte werden abgewiesen (nichts geschrieben)
    assert not set_absence(conn, USER, "2026-12-05", "kur")
    assert not set_absence(conn, USER, "2026-12-05", "urlaub", 0.3)
    assert get_absences_for_range(conn, USER, "2026-12-05", "2026-12-05") == {}


def test_replace_absences_is_one_transaction_for_restore(conn):
    old = {"2026-12-01": ("urlaub", 1.0, "x")}
    replace_absences(conn, USER, ["2026-12-01"], old)
    replace_absences(conn, USER, ["2026-12-01", "2026-12-02"], {"2026-12-02": ("krank", 1.0)})
    assert get_absences_for_range(conn, USER, "2026-12-01", "2026-12-02") == {"2026-12-02": ("krank", 1.0)}
    replace_absences(conn, USER, ["2026-12-01", "2026-12-02"], old)  # Rückgängig
    assert get_absences_for_range(conn, USER, "2026-12-01", "2026-12-02", with_note=True) == old


def test_migration_adds_absences_to_old_db(tmp_path):
    path = str(tmp_path / "old.db")
    raw = sqlite3.connect(path)
    raw.executescript(
        "CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL);"
        "INSERT INTO users(name) VALUES ('alt');"
    )
    raw.commit()
    raw.close()
    c = create_connection(path)
    assert get_absences_for_range(c, "alt", "2026-01-01", "2026-12-31") == {}  # fehlende Tabelle: leer
    create_main_table(c)
    create_main_table(c)  # idempotent
    assert set_absence(c, "alt", "2026-03-02", "urlaub")
    assert get_absences_for_range(c, "alt", "2026-03-01", "2026-03-31") == {"2026-03-02": ("urlaub", 1.0)}
    c.close()


# ---------------------------------------------------------------------------
# Soll-Regel
# ---------------------------------------------------------------------------


def test_effective_day_target_rules():
    mon, fri, sat = date(2026, 12, 7), date(2026, 12, 11), date(2026, 12, 12)
    assert effective_day_target(mon, CFG) == 8
    assert effective_day_target(mon, CFG, ("urlaub", 1.0)) == 0
    assert effective_day_target(mon, CFG, ("urlaub", 0.5)) == 4
    assert effective_day_target(fri, CFG, ("krank", 0.5)) == 3
    assert effective_day_target(mon, CFG, ("frei", 1.0)) == 8  # Gleittag: Soll bleibt
    assert effective_day_target(sat, CFG, ("urlaub", 1.0)) == 0
    assert effective_day_target(date(2026, 12, 25), CFG) == 0  # Feiertag
    assert absence_label(("urlaub", 0.5)) == "½ Urlaub" and absence_label(("frei", 1.0)) == "Frei"
    assert absence_label(None) == ""
    assert (fmt_days(1), fmt_days(2.5), fmt_days(0.5), fmt_days(3)) == ("1 Tag", "2,5 Tage", "½ Tag", "3 Tage")


def test_workdays_between_skips_weekends_and_holidays():
    days = absence_dialog.workdays_between(date(2026, 12, 24), date(2026, 12, 29), CFG)
    # 25./26. Feiertag/Sa, 27. So
    assert days == [date(2026, 12, 24), date(2026, 12, 28), date(2026, 12, 29)]


# ---------------------------------------------------------------------------
# Monat (Rechnung)
# ---------------------------------------------------------------------------


def test_compute_month_with_absences():
    hours = {"2026-12-01": {"A": 8.0}, "2026-12-07": {"A": 4.0, "B": 1.0}}
    absences = {
        "2026-12-02": ("urlaub", 1.0),
        "2026-12-03": ("krank", 1.0),
        "2026-12-04": ("frei", 1.0),
        "2026-12-07": ("urlaub", 0.5),
        "2026-12-14": ("urlaub", 1.0),  # geplant (Zukunft)
    }
    stats = compute_month(2026, 12, hours, {}, CFG, NOON, absences=absences)
    days = stats["days"]
    for d in (2, 3, 4):
        assert days[date(2026, 12, d)]["missing"] is False
        assert days[date(2026, 12, d)]["absence"] == absences[f"2026-12-0{d}"]
    assert days[date(2026, 12, 7)]["target"] == 4
    # Soll bis heute: 1. 8 + 2./3. 0 + 4. (frei) 6 + 7. 4 + heute mittags 0 = 18
    assert stats["soll"] == pytest.approx(18.0)
    assert stats["ist"] == pytest.approx(13.0)
    assert stats["saldo"] == pytest.approx(-5.0)
    assert stats["absence_days"] == {"urlaub": 2.5, "krank": 1.0, "frei": 1.0}
    # Ohne Abwesenheiten wären 2./3./4. »fehlt«
    plain = compute_month(2026, 12, hours, {}, CFG, NOON)
    assert all(plain["days"][date(2026, 12, d)]["missing"] for d in (2, 3, 4))
    assert plain["soll"] == pytest.approx(38.0)


def test_compute_month_project_filter():
    hours = {"2026-12-01": {"A": 6.0, "B": 2.0}, "2026-12-02": {"B": 3.0}}
    stats = compute_month(2026, 12, hours, {}, CFG, NOON, project_filter="A")
    days = stats["days"]
    assert stats["ist"] == pytest.approx(6.0)
    assert days[date(2026, 12, 2)]["ist"] == 0 and days[date(2026, 12, 2)]["missing"] is False
    assert days[date(2026, 12, 3)]["missing"] is True
    assert stats["projects"] == {"A": 6.0, "B": 5.0}  # Fußzeile zeigt weiter alle
    assert stats["open"] == 1
    # Soll/Saldo über alle Projekte (ausgeblendet, aber konsistent)
    assert stats["saldo"] == pytest.approx(11.0 - stats["soll"])


def test_gleitzeit_urlaub_vs_frei():
    hours = {}
    start = date(2026, 11, 30)  # Mo
    base = gleitzeit_balance(hours, start, 0.0, CFG, NOON)
    # 30.11.–4.12.: 8+8+8+8+6, Wochenende 0, Mo 7.12. 8, heute (Di, mittags) 0
    assert base == pytest.approx(-46.0)
    urlaub = gleitzeit_balance(hours, start, 0.0, CFG, NOON, absences={"2026-11-30": ("urlaub", 1.0)})
    frei = gleitzeit_balance(hours, start, 0.0, CFG, NOON, absences={"2026-11-30": ("frei", 1.0)})
    assert urlaub == pytest.approx(base + 8.0)
    assert frei == pytest.approx(base)  # Gleittag baut Überstunden ab


# ---------------------------------------------------------------------------
# Prognose
# ---------------------------------------------------------------------------

TODAY = date(2026, 5, 20)  # Mi; Fenster 23.03.–17.05.2026 (siehe test_forecast)
MONDAY = date(2026, 5, 18)
FCFG = {**utils.DEFAULT_CONFIG, "holiday_country": "DE", "holiday_subdiv": "NW"}


def _tue_history(values):
    first = MONDAY - timedelta(weeks=8) + timedelta(days=1)
    return {first + timedelta(weeks=i): ({"Alpha": v} if v else {}) for i, v in enumerate(values)}


def test_forecast_excludes_absences_and_counts_forgotten_days():
    hist = _tue_history([8, 8, 2, 8, 0, 0, 9, 7])
    first = MONDAY - timedelta(weeks=8) + timedelta(days=1)
    absences = {
        (first + timedelta(weeks=2)).isoformat(): ("urlaub", 0.5),  # 2 h am halben Urlaubstag: raus
        (first + timedelta(weeks=4)).isoformat(): ("krank", 1.0),  # 0 h, krank: raus
    }
    st = forecast.weekday_stats(hist, FCFG, TODAY, absences=absences)[1]
    assert st["samples"] == 5 and st["expected"] == 8  # 8, 8, 8, 9, 7
    assert st["forgotten"] == 1  # Woche 6: 0 h ohne Abwesenheit
    fc = forecast.build_forecast(hist, FCFG, MONDAY + timedelta(weeks=1), TODAY, absences=absences)
    assert fc["forgotten"] == 1


def test_forecast_planned_vacation_next_week():
    hist = {}
    for wd in range(5):
        for i in range(8):
            hist[MONDAY - timedelta(weeks=8 - i) + timedelta(days=wd)] = {"Alpha": 8}
    nxt = MONDAY + timedelta(weeks=1)  # Pfingstmontag 25.05. = Feiertag
    absences = {
        (nxt + timedelta(days=1)).isoformat(): ("urlaub", 1.0),
        (nxt + timedelta(days=2)).isoformat(): ("urlaub", 0.5),
        (nxt + timedelta(days=3)).isoformat(): ("frei", 1.0),
    }
    fc = forecast.build_forecast(hist, FCFG, nxt, TODAY, absences=absences)
    tue, wed, thu, fri = fc["days"][1:5]
    assert (tue["method"], tue["expected"], tue["target"]) == ("abwesend", 0.0, 0.0)
    assert wed["expected"] == pytest.approx(4.0) and wed["target"] == pytest.approx(4.0)
    assert (thu["method"], thu["expected"], thu["target"]) == ("abwesend", 0.0, 8.0)  # Gleittag: Soll bleibt
    assert fri["expected"] == pytest.approx(8.0)
    assert fc["target_total"] == pytest.approx(0 + 0 + 4 + 8 + 8)
    assert fc["projected_total"] == pytest.approx(12.0)
    assert fc["saldo"] == pytest.approx(-8.0)
    assert "Di Urlaub" in forecast.build_plan_prompt(fc, {})


# ---------------------------------------------------------------------------
# App: Erinnerung, Monat/Woche, Dialog, Menüs
# ---------------------------------------------------------------------------


def test_reminder_suppressed_on_full_absence_day(app, monkeypatch):
    import app as app_module

    notes = []
    monkeypatch.setattr(app, "_notify", lambda msg, ms=60000: notes.append(msg))
    monkeypatch.setattr(app_module, "get_idle_seconds", lambda: 5)
    app.config.update(remind_no_timer=True, remind_window="00:00-23:59", target_hours=[24.0] * 7)
    if datetime.now().strftime("%H:%M") >= "23:59" or utils.target_hours_for(date.today(), app.config) == 0:
        pytest.skip("Randzeit/Feiertag")
    app._timer_seen_running_ts = 0
    app._last_no_timer_reminder = 0
    set_absence(app.db_conn, USER, date.today(), "urlaub")
    app._remind_no_timer()
    assert notes == []
    set_absence(app.db_conn, USER, date.today(), "urlaub", 0.5)  # halber Tag: Erinnerung bleibt
    app._remind_no_timer()
    assert len(notes) == 1


def _month_cell(mv, d):
    for r, row in enumerate(mv._cell_days):
        for c, cd in enumerate(row):
            if cd == d:
                return mv._cells[r][c]
    raise AssertionError(d)


def _prev_month_day(n):
    return (date.today().replace(day=1) - timedelta(days=1)).replace(day=n)


def test_month_view_absence_cells_footer_and_soll(app):
    app.config.update(target_hours=[8.0] * 7, holiday_country="XX", balance_start_date="")
    d10, d11, d12, d13 = (_prev_month_day(n) for n in (10, 11, 12, 13))
    _session(app, "A", d12, 9, 2)
    set_absence(app.db_conn, USER, d10, "urlaub")
    set_absence(app.db_conn, USER, d11, "krank")
    set_absence(app.db_conn, USER, d12, "urlaub", 0.5)
    set_absence(app.db_conn, USER, d13, "frei")
    app._show_month_view()
    wv = app.week_view
    wv.scroll_back()
    mv = wv.month_view
    assert _month_cell(mv, d10)["total"].cget("text") == "Urlaub"
    assert _month_cell(mv, d11)["total"].cget("text") == "Krank"
    assert _month_cell(mv, d12)["total"].cget("text") == "2:00"
    assert _month_cell(mv, d12)["abs"].cget("text") == "½U"
    assert _month_cell(mv, d13)["total"].cget("text") == "Frei"
    assert _month_cell(mv, _prev_month_day(14))["total"].cget("text") == "fehlt"
    assert "Abwesend: Urlaub" in _month_cell(mv, d10)["tip"]._text
    n_days = (date.today().replace(day=1) - timedelta(days=1)).day
    soll = n_days * 8 - 8 - 8 - 4  # Urlaub, Krank, ½ Urlaub; Frei zählt voll
    assert mv._month_lbl.cget("text") == f"Monat: Ist 2:00 h · Soll {soll}:00 h · "
    assert mv._abs_lbl.cget("text") == "Urlaub 1,5 Tage · Krank 1 Tag · Frei 1 Tag"
    app._show_day_view()


def test_month_view_respects_legend_filter(app):
    app.config.update(
        target_hours=[8.0] * 7, holiday_country="XX", balance_start_date=_prev_month_day(1).strftime("%Y-%m-%d")
    )
    d10 = _prev_month_day(10)
    _session(app, "A", d10, 9, 2)
    _session(app, "B", d10, 12, 1)
    app._show_month_view()
    wv = app.week_view
    wv.scroll_back()
    mv = wv.month_view
    assert mv._gleit_lbl.cget("text") != ""
    wv.toggle_filter("A")
    assert wv._title_label.cget("text").endswith(" · A")
    assert _month_cell(mv, d10)["total"].cget("text") == "2:00"
    assert mv._month_lbl.cget("text") == "Monat · A: Ist 2:00 h"
    assert mv._saldo_lbl.cget("text") == "" and mv._gleit_lbl.cget("text") == ""
    labels = mv._proj_frame.winfo_children()
    assert [w.cget("text") for w in labels][:2] == ["█ A 2:00", "█ B 1:00"]
    assert labels[1].cget("fg") == "#909090"
    app.master.update()
    labels[0].event_generate("<Button-1>")  # Klick aufs Filterprojekt → wieder alle
    assert wv.filter_project is None
    assert mv._month_lbl.cget("text").startswith("Monat: Ist 3:00 h")
    app._show_day_view()


def test_week_view_absence_label_and_adjusted_soll(app):
    app.config.update(target_hours=[8.0] * 7, holiday_country="XX")
    today = date.today()
    monday = today - timedelta(days=today.weekday()) - timedelta(weeks=1)
    _session(app, "A", monday + timedelta(days=1), 9, 2)
    set_absence(app.db_conn, USER, monday, "urlaub")
    set_absence(app.db_conn, USER, monday + timedelta(days=1), "urlaub", 0.5, "Zahnarzt")
    set_absence(app.db_conn, USER, monday + timedelta(days=2), "frei")
    app._show_week_view()
    wv = app.week_view
    wv.scroll_back()
    texts = [[c.cget("text") for c in cell.winfo_children()] for cell in wv._day_frames]
    assert "Urlaub" in texts[0] and "—" not in texts[0]
    assert "½ Urlaub" in texts[1] and "2:00 h" in texts[1]
    assert "Frei" in texts[2]
    assert "Abwesend: ½ Urlaub (Zahnarzt)" in wv._cell_tips[1]._text
    summary = "".join(c.cget("text") for c in reversed(wv._summary_frame.winfo_children()))
    # 7 × 8 − 8 (Urlaub) − 4 (½ Urlaub) = 44; Frei zählt voll
    assert "Soll 44:00 h" in summary and "Saldo -42:00 h" in summary
    app._show_day_view()


def _labels(menu):
    return [menu.entrycget(i, "label") for i in range(menu.index("end") + 1) if menu.type(i) == "command"]


def test_context_menus_offer_absence_entries(app, monkeypatch):
    popped = []
    monkeypatch.setattr(Menu, "tk_popup", lambda self, *a, **k: popped.append(self))
    d = _prev_month_day(10)
    set_absence(app.db_conn, USER, d, "krank")
    m = absence_dialog.build_absence_menu(app, app.master, d, ("krank", 1.0))
    assert _labels(m) == ["Abwesenheit eintragen...", "Abwesenheit entfernen (Krank)"]
    assert m.entrycget(1, "state") == "normal"
    m2 = absence_dialog.build_absence_menu(app, app.master, d, None)
    assert m2.entrycget(1, "state") == "disabled"
    # Monat: Rechtsklick auf eine Zelle
    app._show_month_view()
    app.week_view.scroll_back()
    mv = app.week_view.month_view
    r, c = next((r, c) for r, row in enumerate(mv._cell_days) for c, cd in enumerate(row) if cd == d)
    mv._on_day_menu(r, c, SimpleNamespace(x_root=0, y_root=0))
    assert _labels(popped[-1])[1] == "Abwesenheit entfernen (Krank)"
    # Woche: Rechtsklick (auch auf zukünftige Tage möglich)
    app.week_view.set_mode("week")
    app.week_view.refresh()
    app.week_view._on_cell_menu(6, SimpleNamespace(x_root=0, y_root=0))
    assert _labels(popped[-1])[0] == "Abwesenheit eintragen..."
    app._show_day_view()
    # Tagesliste: Eintrag am Ende des Kontextmenüs
    app.day_list_view._show_row_context_menu(SimpleNamespace(x=5, y=5000, x_root=0, y_root=0))
    assert "Abwesenheit eintragen..." in _labels(popped[-1])
    # Sitzung-Menü
    sm = app._session_menu
    assert "Abwesenheit eintragen..." in _labels(sm)


def test_dialog_range_entry_skips_weekends_holidays_with_undo(app, monkeypatch):
    app.config.update(target_hours=[8, 8, 8, 8, 8, 0, 0], holiday_country="DE", holiday_subdiv="NW")
    warnings = []
    monkeypatch.setattr(absence_dialog.messagebox, "showwarning", lambda *a, **k: warnings.append(a[1]))
    dlg = absence_dialog.AbsenceDialog(app, date(2026, 12, 24))
    assert dlg.half_check.cget("state") == "normal"
    dlg.to_var.set("29.12.2026")
    assert dlg.half_check.cget("state") == "disabled" and dlg.half_var.get() is False
    dlg.note_var.set("Weihnachten")
    assert dlg.save() is True
    got = get_absences_for_range(app.db_conn, USER, "2026-12-24", "2026-12-29", with_note=True)
    assert sorted(got) == ["2026-12-24", "2026-12-28", "2026-12-29"]
    assert got["2026-12-28"] == ("urlaub", 1.0, "Weihnachten")
    assert app._status_info_label.cget("text") == "Urlaub eingetragen: 3 Tage"
    app._undo_last()
    assert get_absences_for_range(app.db_conn, USER, "2026-12-24", "2026-12-29") == {}
    assert warnings == []


def test_dialog_half_day_overwrite_remove_and_validation(app, monkeypatch):
    app.config.update(target_hours=[8.0] * 5 + [0.0, 0.0], holiday_country="XX")
    warnings = []
    monkeypatch.setattr(absence_dialog.messagebox, "showwarning", lambda *a, **k: warnings.append(a[1]))
    day = date(2026, 12, 8)
    set_absence(app.db_conn, USER, day, "urlaub", 1.0, "alt")
    dlg = absence_dialog.AbsenceDialog(app, day)
    assert dlg.kind_combo.get() == "Urlaub" and dlg.note_var.get() == "alt"  # vorbelegt
    dlg.kind_combo.set("Krank")
    dlg.half_var.set(True)
    assert dlg.save()
    assert get_absences_for_range(app.db_conn, USER, day, day) == {"2026-12-08": ("krank", 0.5)}
    assert app._status_info_label.cget("text") == "Krank eingetragen: ½ Tag"
    # Validierung
    dlg = absence_dialog.AbsenceDialog(app, day)
    dlg.from_var.set("10.12.2026")
    dlg.to_var.set("09.12.2026")
    assert dlg.save() is False and "vor" in warnings[-1]
    dlg.from_var.set("12.12.2026")
    dlg.to_var.set("13.12.2026")
    assert dlg.save() is False and "kein Arbeitstag" in warnings[-1]
    dlg.from_var.set("kaputt")
    assert dlg.save() is False
    # Entfernen über den Dialog (Tag hat eine Abwesenheit) + Rückgängig
    dlg.from_var.set("08.12.2026")
    dlg.to_var.set("08.12.2026")
    assert dlg.remove() is True
    assert get_absences_for_range(app.db_conn, USER, day, day) == {}
    app._undo_last()
    assert get_absences_for_range(app.db_conn, USER, day, day) == {"2026-12-08": ("krank", 0.5)}
    # Frei (Gleitzeit) über die Combobox
    dlg = absence_dialog.AbsenceDialog(app, date(2026, 12, 9))
    dlg.kind_combo.set("Frei (Gleitzeit)")
    assert dlg.save()
    assert get_absences_for_range(app.db_conn, USER, "2026-12-09", "2026-12-09") == {"2026-12-09": ("frei", 1.0)}


def test_open_absence_dialog_from_app_defaults_to_selected_day(app, monkeypatch):
    opened = []
    monkeypatch.setattr(absence_dialog, "AbsenceDialog", lambda a, d: opened.append(d))
    app.open_absence_dialog()
    assert opened == [datetime.strptime(app.date_entry.get(), "%d-%m-%Y").date()]
    app.open_absence_dialog(date(2026, 1, 5))
    assert opened[-1] == date(2026, 1, 5)


def test_forecast_dialog_shows_absence_and_forgotten_note(app, monkeypatch):
    from forecast_view import ForecastDialog

    app.config.update(target_hours=[8.0] * 5 + [0.0, 0.0], holiday_country="XX")
    today = date.today()
    window_monday = forecast.week_monday(today) - timedelta(weeks=2)
    monkeypatch.setattr(forecast, "load_history", lambda *_a, **_k: {window_monday: {}})
    next_tue = forecast.week_monday(today) + timedelta(weeks=1, days=1)
    set_absence(app.db_conn, USER, next_tue, "urlaub")
    dlg = ForecastDialog(app)
    try:
        assert "1 Tag ohne Eintrag ignoriert" in dlg._note.cget("text")
        dlg._step(1)
        texts = [w.cget("text") for w in dlg._table.winfo_children()]
        assert "Urlaub" in texts
        tue = dlg.fc["days"][1]
        assert tue["method"] == "abwesend" and tue["target"] == 0
        assert dlg.fc["target_total"] == pytest.approx(32.0)
    finally:
        dlg.win.destroy()
