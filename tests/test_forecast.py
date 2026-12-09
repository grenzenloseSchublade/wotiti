"""Wochenprognose (forecast.py) und Prognose-/KI-Plan-Dialog."""

import contextlib
import re
from datetime import date, datetime, timedelta
from tkinter import Tk

import pytest

import ai_assist
import db_helper
import forecast
import utils
from db_helper import (
    create_connection,
    create_daily_notes_table,
    create_events_table,
    create_main_table,
    log_start,
    log_stop,
    set_daily_note,
)

# Mi 20.05.2026; Fenster = 8 Wochen ab Mo 23.03.2026 bis So 17.05.2026.
# NRW-Feiertage im Fenster: Karfreitag 03.04., Ostermontag 06.04.,
# 1. Mai (Fr), Christi Himmelfahrt 14.05. (Do). Nächste Woche: Pfingstmontag 25.05.
TODAY = date(2026, 5, 20)
MONDAY = date(2026, 5, 18)
CFG = {**utils.DEFAULT_CONFIG, "holiday_country": "DE", "holiday_subdiv": "NW"}


def _mondays():
    first = MONDAY - timedelta(weeks=8)
    return [first + timedelta(weeks=i) for i in range(8)]


def _history(weekday_hours: dict[int, list], project="Alpha") -> dict:
    """{wochentag: [h je Woche (8)]} → history-Dict; Werte als dict = mehrere Projekte."""
    hist = {}
    for wd, values in weekday_hours.items():
        for monday, v in zip(_mondays(), values, strict=True):
            d = monday + timedelta(days=wd)
            hist[d] = v if isinstance(v, dict) else ({project: v} if v else {})
    return hist


def test_history_days_cover_eight_weeks_plus_current():
    days = forecast.history_days(TODAY)
    assert days[0] == date(2026, 3, 23) and days[-1] == TODAY
    assert len(days) == 8 * 7 + 3


def test_median_excludes_holidays_and_absent_workdays():
    # Mondays: 23.03. 6h, 30.03. 7h, 06.04. Ostermontag 10h (raus),
    # 13.04. 8h, 20.04. 9h, 27.04. 7h, 04.05. 0h (ohne Eintrag = vergessen, raus), 11.05. 8h
    hist = _history({0: [6, 7, 10, 8, 9, 7, 0, 8]})
    stats = forecast.weekday_stats(hist, CFG, TODAY)
    assert stats[0]["method"] == "median"
    assert stats[0]["samples"] == 6
    assert stats[0]["expected"] == pytest.approx(7.5)
    assert stats[0]["forgotten"] == 1  # 04.05.: weder Zeit noch Abwesenheit


def test_weekend_zero_days_count_so_rare_work_stays_zero():
    hist = _history({5: [0, 0, 4, 0, 0, 0, 0, 0]})
    st = forecast.weekday_stats(hist, CFG, TODAY)[5]
    assert st["samples"] == 8 and st["expected"] == 0
    fc = forecast.build_forecast(hist, CFG, MONDAY + timedelta(weeks=1), TODAY)
    assert fc["days"][5]["expected"] == 0


def test_project_shares_mean_over_sample_days():
    tue = [{"Alpha": 6, "Beta": 2}, {"Alpha": 4, "Beta": 4}] * 4
    hist = _history({1: tue})
    fc = forecast.build_forecast(hist, CFG, MONDAY + timedelta(weeks=1), TODAY)
    day = fc["days"][1]
    assert day["expected"] == pytest.approx(8.0)
    assert day["by_project"]["Alpha"] == pytest.approx(8 * 0.625)
    assert day["by_project"]["Beta"] == pytest.approx(8 * 0.375)


def test_current_week_projection_uses_actual_and_live():
    hist = _history({wd: [8] * 8 for wd in range(5)})
    # Do 14.05. (Himmelfahrt) fällt aus dem Do-Fenster — 7 Stichproben reichen.
    hist[MONDAY] = {"Alpha": 9}
    hist[MONDAY + timedelta(days=1)] = {"Alpha": 5}
    hist[TODAY] = {"Alpha": 2}
    fc = forecast.build_forecast(hist, CFG, MONDAY, TODAY, live={"Beta": 1})
    assert fc["current"]
    days = fc["days"]
    assert days[0]["actual"] == 9 and days[1]["actual"] == 5
    assert days[2]["actual"] == pytest.approx(3) and days[2]["is_today"]
    assert days[3]["actual"] is None
    # 9 + 5 + max(3, 8) + 8 + 8
    assert fc["projected_total"] == pytest.approx(38)
    assert fc["actual_so_far"] == pytest.approx(17)
    assert fc["target_total"] == 40
    assert fc["saldo"] == pytest.approx(-2)
    # Heute: Ist Alpha 2 + Beta 1, Rest 5 h nach Anteilen (100 % Alpha)
    assert fc["by_project"]["Beta"] == pytest.approx(1)
    assert fc["by_project"]["Alpha"] == pytest.approx(9 + 5 + 2 + 5 + 16)


def test_little_data_falls_back_to_target_and_marks_holiday():
    hist = _history({0: [0, 0, 0, 0, 0, 0, 8, 8]})
    nxt = forecast.build_forecast(hist, CFG, MONDAY + timedelta(weeks=1), TODAY)
    assert not nxt["enough_data"]
    mon = nxt["days"][0]
    assert mon["holiday"] and mon["expected"] == 0 and mon["target"] == 0  # Pfingstmontag
    tue = nxt["days"][1]
    assert tue["method"] == "soll" and tue["expected"] == 8
    assert nxt["target_total"] == 32 and nxt["projected_total"] == 32
    empty = forecast.build_forecast({}, CFG, MONDAY, TODAY)
    # Mo+Di schon vorbei ohne Ist → je -8 h
    assert empty["by_project"] == {} and empty["saldo"] == pytest.approx(-16)


def test_weekly_project_averages_ignore_weeks_without_data():
    hist = _history({0: [0, 0, 0, 0, 0, 0, 8, 4]})
    assert forecast.weekly_project_averages(hist, TODAY) == {"Alpha": pytest.approx(6)}


@pytest.fixture
def conn(tmp_path):
    c = create_connection(str(tmp_path / "f.db"))
    create_main_table(c)
    create_events_table(c)
    create_daily_notes_table(c)
    yield c
    c.close()


def test_load_history_single_db_scan(conn, monkeypatch):
    day = TODAY - timedelta(weeks=3)
    log_start("Alpha", "Hans", timestamp=datetime.combine(day, datetime.min.time()).replace(hour=8), conn=conn)
    log_stop("Alpha", "Hans", timestamp=datetime.combine(day, datetime.min.time()).replace(hour=12), conn=conn)
    calls = []
    orig = db_helper._hours_by_project_day
    monkeypatch.setattr(db_helper, "_hours_by_project_day", lambda *a, **k: calls.append(1) or orig(*a, **k))
    hist = forecast.load_history(conn, "Hans", TODAY)
    assert len(calls) == 1
    assert len(hist) == 8 * 7 + 3
    assert hist[day] == {"Alpha": pytest.approx(4)}


def test_plan_prompt_has_only_aggregates_and_notes_opt_in(conn):
    set_daily_note(conn, "Hans", "Alpha", (TODAY - timedelta(days=2)).isoformat(), "Login-Bug\nReview")
    set_daily_note(conn, "Hans", "Alpha", (TODAY - timedelta(days=30)).isoformat(), "Uralt")
    notes = forecast.recent_notes(conn, "Hans", TODAY)
    assert notes == {"Alpha": ["Login-Bug", "Review"]}
    hist = _history({wd: [8] * 8 for wd in range(5)})
    fc = forecast.build_forecast(hist, CFG, MONDAY, TODAY)
    avg = forecast.weekly_project_averages(hist, TODAY)
    text = forecast.build_plan_prompt(fc, avg)
    assert "KW 21" in text and "Alpha" in text and "Soll Woche: 40,0 h" in text
    assert "Login-Bug" not in text and "Hans" not in text
    assert not re.search(r"\d{1,2}:\d{2}", text)  # keine Uhrzeiten
    assert "Login-Bug; Review" in forecast.build_plan_prompt(fc, avg, notes)


# ---------------------------------------------------------------------------
# Dialog
# ---------------------------------------------------------------------------


@pytest.fixture
def app():
    from app import App

    root = Tk()
    inst = App(root)
    yield inst
    root.destroy()


def _texts(widget):
    out, stack = [], [widget]
    while stack:
        w = stack.pop()
        stack.extend(w.winfo_children())
        with contextlib.suppress(Exception):
            out.append(str(w.cget("text")))
    return out


def _session(app, project, day, h1, h2):
    name = app._get_name_silent()
    base = datetime.combine(day, datetime.min.time())
    log_start(project=project, name=name, timestamp=base.replace(hour=h1), conn=app.db_conn)
    log_stop(project=project, name=name, timestamp=base.replace(hour=h2), conn=app.db_conn)


def test_menu_entry_and_indices(app):
    menu = app._extras_menu
    labels = [menu.entrycget(i, "label") for i in range(menu.index("end") + 1)]
    assert labels.index("Wochenprognose...") == labels.index("Buchungstext formulieren (KI)...") + 1
    assert menu.entrycget(app._ai_menu_index, "label") == "Buchungstext formulieren (KI)..."
    assert menu.entrycget(app._stats_menu_index, "label") == "Auswertung (Dashboard)"


def test_forecast_dialog_renders_and_navigates(app):
    today = datetime.now().date()
    for w in range(1, 5):
        _session(app, "Alpha", today - timedelta(weeks=w), 8, 14)
    app.open_forecast_view()
    dlg = app._forecast_dialog
    texts = _texts(dlg.win)
    assert any(t.startswith("KW ") and "diese Woche" in t for t in texts)
    assert any(t.startswith("Woche: Ist bisher") for t in texts)
    assert any("Alpha" in t for t in texts)
    assert str(dlg._btn_prev.cget("state")) == "disabled"
    assert str(dlg._btn_ai.cget("state")) == "disabled"  # KI aus
    dlg._step(1)
    assert any("nächste Woche" in t for t in _texts(dlg.win))
    assert str(dlg._btn_next.cget("state")) == "disabled"
    dlg._step(1)  # bleibt bei nächster Woche
    assert dlg.offset == 1
    app.open_forecast_view()  # wiederverwendet
    assert app._forecast_dialog is dlg


def test_ai_plan_dialog_preview_and_send(app, monkeypatch):
    import forecast_view

    monkeypatch.delenv("WOTITI_AI_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    today = datetime.now().date()
    _session(app, "Alpha", today - timedelta(weeks=1), 8, 12)
    set_daily_note(app.db_conn, app._get_name_silent(), "Alpha", (today - timedelta(weeks=1)).isoformat(), "Geheim")
    app.config.update(ai_enabled=True, ai_provider="anthropic", ai_api_key=ai_assist.protect_key("sk"))
    app.open_forecast_view()
    dlg = app._forecast_dialog
    assert str(dlg._btn_ai.cget("state")) == "normal"
    dlg._ai_plan()
    plan = [w for w in dlg.win.winfo_children() if w.winfo_class() == "Toplevel"][-1]
    assert plan.title() == "Wochenplan (KI)"
    preview = next(w for w in plan.winfo_children() if w.winfo_class() == "Text")
    assert "Geheim" not in preview.get("1.0", "end")
    check = next(w for w in plan.winfo_children() if w.winfo_class() == "Checkbutton")
    check.invoke()
    assert "Geheim" in preview.get("1.0", "end")

    sent = {}

    def fake_async(master, cfg, text, on_done, system=ai_assist.SYSTEM_PROMPT):
        sent.update(text=text, system=system)
        on_done("- Mo: Alpha 8 h", None)

    monkeypatch.setattr(forecast_view.ai_assist, "complete_async", fake_async)
    send = next(
        w
        for f in plan.winfo_children()
        if f.winfo_class() == "Frame"
        for w in f.winfo_children()
        if w.cget("text") == "Senden"
    )
    send.invoke()
    assert sent["system"] == forecast.PLAN_SYSTEM_PROMPT
    assert "Geheim" in sent["text"]
    result = [w for w in plan.winfo_children() if w.winfo_class() == "Text"][-1]
    assert result.get("1.0", "end").strip() == "- Mo: Alpha 8 h"
