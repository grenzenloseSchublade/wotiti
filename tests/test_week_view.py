"""Tests für die Wochen-Kachel (WeekView): Tages-Klick, Filter, Navigation, Summen, Übertragen."""

from datetime import date, datetime, timedelta
from tkinter import Label, Tk

import pytest

# sys.path auf src/ setzt bereits tests/conftest.py (läuft vor allen Testmodulen).
import week_view as week_view_module
from app import App
from db_helper import get_daily_meta, log_start, log_stop

USER = "test_user"


@pytest.fixture
def app_instance():
    root = Tk()
    app = App(root)
    yield app
    root.destroy()


def _seed_hour(app, day, project="A", start_hour=9):
    """Legt eine 1h-Session am gegebenen Tag an."""
    ts = datetime(day.year, day.month, day.day, start_hour, 0)
    log_start(project=project, name=USER, timestamp=ts, conn=app.db_conn)
    log_stop(project=project, name=USER, timestamp=ts + timedelta(hours=1), conn=app.db_conn)


def _seed_today(app, projects=("A", "B")):
    """Heute je Projekt eine 1h-Session (9:00, 11:00, ...), Nutzer ausgewählt."""
    today = date.today()
    for i, project in enumerate(projects):
        _seed_hour(app, today, project, start_hour=9 + 2 * i)
    app.name_entry.set(USER)
    app.project_entry.set(projects[0])
    return today.strftime("%Y-%m-%d")


def _summary_text(week_view) -> str:
    """Summenzeile »Σ … · Soll … · Saldo …« (rechtsbündig gepackt → umdrehen)."""
    return "".join(c.cget("text") for c in reversed(week_view._summary_frame.winfo_children()))


def _legend(week_view) -> list[str]:
    return [c.cget("text") for c in week_view._legend_frame.winfo_children()]


def _cell_texts(cell) -> list[str]:
    return [c.cget("text") for c in cell.winfo_children() if isinstance(c, Label)]


def test_week_cell_tooltip_bindings_do_not_accumulate(app_instance):
    """Regression Freeze-Bug: jeder refresh() band früher drei weitere
    Event-Handler (add="+") pro persistenter Tageszelle — unbegrenzt wachsend."""
    _seed_today(app_instance)
    week_view = app_instance.week_view
    week_view.refresh()
    counts_before = [len(cell.bind("<Enter>").split("\n")) for cell in week_view._day_frames]
    for _ in range(5):
        week_view.refresh()
    assert [len(cell.bind("<Enter>").split("\n")) for cell in week_view._day_frames] == counts_before


def test_week_day_click_opens_transfer_view_without_toggle(app_instance, monkeypatch):
    """Regression: Klick in eine Tageszelle öffnet die Übertragen-Ansicht DIESES
    Tages — früher toggelte ein Klick auf die Tagessumme still alle Projekte.
    Zukünftige Tage sind nicht klickbar."""
    iso_today = _seed_today(app_instance, projects=("A", "B"))
    opened = []
    monkeypatch.setattr(app_instance, "open_transfer_view", lambda day=None: opened.append(day))
    week_view = app_instance.week_view
    app_instance.master.geometry("900x1000")
    app_instance._show_week_view()
    app_instance.master.update()
    col = date.today().weekday()
    cell = week_view._day_frames[col]
    # Klick auf Tagessumme, Datum, Balken und Zellhintergrund — alle öffnen.
    children = cell.winfo_children()
    assert all("<Button-1>" in w.bind() for w in children)
    # Nur sichtbare Widgets erhalten synthetische Events (kleines Testfenster
    # kann untere Balken-Segmente abschneiden).
    clickable = [w for w in (*children, cell) if w.winfo_viewable()]
    assert len(clickable) >= 4
    for widget in clickable:
        widget.event_generate("<Button-1>")
    assert opened == [date.today()] * len(clickable)
    for project in ("A", "B"):
        assert get_daily_meta(app_instance.db_conn, USER, project, iso_today)["transferred"] is False

    if col < 6:
        week_view._on_cell_click(col + 1)  # morgen
        assert len(opened) == len(clickable)


def test_week_legend_click_filters_project(app_instance):
    """Legenden-Klick filtert die Woche (Balken, Σ, „✓ Woche"); ohne Soll/Saldo.
    In einer leeren Woche bleibt das Filterprojekt anklickbar, der Filter also lösbar."""
    iso_today = _seed_today(app_instance, projects=("A", "B"))
    week_view = app_instance.week_view
    app_instance._show_week_view()
    app_instance.master.update()

    label_a = next(c for c in week_view._legend_frame.winfo_children() if c.cget("text").startswith("█ A"))
    label_a.event_generate("<Button-1>")
    assert week_view.filter_project == "A"
    # „✓ Woche" wirkt nur auf die sichtbaren Einträge.
    assert week_view._week_items == [("A", iso_today)]
    # Balken des Tages: nur noch ein Segment (A); B bleibt in der Legende wählbar.
    col = date.today().weekday()
    segs = [c for c in week_view._day_frames[col].winfo_children() if isinstance(c, Label) and "█" in c.cget("text")]
    assert len(segs) == 1
    assert any(t.startswith("█ B") for t in _legend(week_view))
    summary = _summary_text(week_view)
    assert summary.startswith("Σ 1:00 h") and "Soll" not in summary

    # Leere Vorwoche: Filterprojekt steht weiter in der Legende → Klick hebt Filter auf.
    week_view.scroll_back()
    app_instance.master.update()
    assert _legend(week_view) == ["█ A 0:00"]
    week_view._legend_frame.winfo_children()[0].event_generate("<Button-1>")
    assert week_view.filter_project is None
    week_view.scroll_forward()
    assert set(week_view._week_items) == {("A", iso_today), ("B", iso_today)}
    app_instance._show_day_view()


def test_week_navigation_moves_date_field_and_clamps(app_instance):
    """‹ › verschieben in 7er-Schritten auch Datumsfeld und Statusleisten-KW;
    › klemmt bei der aktuellen Woche (nie in die Zukunft)."""
    _seed_today(app_instance)
    app_instance.set_today_date()
    week_view = app_instance.week_view
    app_instance._show_week_view()
    assert week_view._btn_forward.cget("state") == "disabled"
    today = date.today()
    prev = today - timedelta(days=7)

    week_view.scroll_back()
    assert week_view.offset == -7
    assert app_instance.date_entry.get() == prev.strftime("%d-%m-%Y")
    assert f"KW {prev.isocalendar()[1]}" in app_instance._status_date_label.cget("text")
    assert week_view._title_label.cget("text") == f"Zeitmaschine · KW {prev.isocalendar()[1]}"
    assert week_view._btn_forward.cget("state") == "normal"

    week_view.scroll_forward()
    week_view.scroll_forward()  # Klemme
    assert week_view.offset == 0
    assert app_instance.date_entry.get() == today.strftime("%d-%m-%Y")
    assert week_view._btn_forward.cget("state") == "disabled"
    app_instance._show_day_view()


def test_week_cell_tooltip_silent_over_segment(app_instance, monkeypatch):
    """Regression: nur EIN Tooltip — über einem Balken-Segment schweigt der Zell-Tooltip."""
    _seed_today(app_instance, projects=("A",))
    week_view = app_instance.week_view
    week_view.show()
    col = date.today().weekday()
    cell_tip = week_view._cell_tips[col]
    seg = next(c for c in week_view._day_frames[col].winfo_children() if isinstance(c, Label) and "█" in c.cget("text"))
    assert str(seg) in cell_tip.blockers

    monkeypatch.setattr(week_view_module, "safe_winfo_containing", lambda w: seg)
    cell_tip._show()
    assert cell_tip._tw is None
    date_label = week_view._day_frames[col].winfo_children()[1]
    monkeypatch.setattr(week_view_module, "safe_winfo_containing", lambda w: date_label)
    cell_tip._show()
    assert cell_tip._tw is not None
    cell_tip._hide()


def test_week_button_marks_week_and_untoggles(app_instance, monkeypatch):
    """„✓ Woche" markiert dialogfrei; „↺ Woche" (Reset) fragt vorher nach.

    Der Wochen-Reset löscht auch einzeln gesetzte Marker samt ursprünglichem
    Übertragungsdatum — daher askyesno NUR in Reset-Richtung; „Nein" lässt
    alles unverändert.
    """
    asks = []
    answer = {"value": True}

    def _ask(*a, **k):
        asks.append(a)
        return answer["value"]

    monkeypatch.setattr(week_view_module.messagebox, "askyesno", _ask)

    iso_today = _seed_today(app_instance, projects=("A", "B"))
    week_view = app_instance.week_view
    week_view.refresh()

    def transferred():
        return {get_daily_meta(app_instance.db_conn, USER, p, iso_today)["transferred"] for p in ("A", "B")}

    week_view._on_week_transfer()
    assert asks == []  # Setzen bleibt dialogfrei
    assert transferred() == {True}

    answer["value"] = False  # Reset mit „Nein": Rückfrage, Status unverändert
    week_view._on_week_transfer()
    assert len(asks) == 1 and transferred() == {True}

    answer["value"] = True  # Reset mit „Ja": zurückgesetzt
    week_view._on_week_transfer()
    assert len(asks) == 2 and transferred() == {False}


def test_ensure_project_colors_saves_once(app_instance, monkeypatch):
    """Neue Projektfarben werden gebatcht persistiert: max. 1 save_config pro Refresh."""
    calls = []
    monkeypatch.setattr(week_view_module, "save_config", lambda cfg: calls.append(1))

    colors = app_instance.week_view._ensure_project_colors(["Neu1", "Neu2", "Neu3"])
    assert len(calls) == 1
    assert len({colors[p] for p in ("Neu1", "Neu2", "Neu3")}) == 3  # distinkte Farben
    app_instance.week_view._ensure_project_colors(["Neu1", "Neu2", "Neu3"])
    assert len(calls) == 1  # alles bekannt → kein weiterer Save


def test_time_machine_offset_week_shows_only_that_weeks_data(app_instance):
    """Zeitfenster-Abfrage: bei offset ≠ 0 nur die Daten der Zielwoche — und umgekehrt."""
    two_weeks_ago = date.today() - timedelta(days=14)
    _seed_hour(app_instance, two_weeks_ago, project="Alt")
    _seed_today(app_instance, projects=("Neu",))
    wv = app_instance.week_view

    wv.refresh()
    assert any("Neu" in t for t in _legend(wv)) and not any("Alt" in t for t in _legend(wv))

    wv.scroll_back()
    wv.scroll_back()
    assert any("Alt 1:00" in t for t in _legend(wv)) and not any("Neu" in t for t in _legend(wv))


@pytest.mark.parametrize(
    "target",
    [
        pytest.param(date(date.today().year, 1, 4), id="kw1_spans_year_boundary"),  # 4.1. immer in KW 1
        pytest.param(date(date.today().year - 1, 12, 28), id="last_kw_prev_year"),  # 28.12. immer in KW 52/53
    ],
)
def test_time_machine_iso_week_at_year_boundary(app_instance, target):
    """ISO-Kalenderwoche Mo–So (nicht rollierend): KW 1 kann Tage des Vorjahres
    enthalten, die letzte KW heißt 52/53 (nie 0/1). Sessions beider
    Kalenderjahre derselben ISO-Woche zählen."""
    monday = target - timedelta(days=target.weekday())
    sunday = monday + timedelta(days=6)
    _seed_hour(app_instance, monday)
    _seed_hour(app_instance, sunday)
    app_instance.name_entry.set(USER)

    cur_monday = date.today() - timedelta(days=date.today().weekday())
    wv = app_instance.week_view
    wv.offset = (monday - cur_monday).days
    wv.refresh()

    kw = target.isocalendar()[1]
    assert kw in (1, 52, 53)
    assert wv._title_label.cget("text") == f"Zeitmaschine · KW {kw}"
    mo_texts, so_texts = _cell_texts(wv._day_frames[0]), _cell_texts(wv._day_frames[6])
    assert mo_texts[:2] == ["Mo", monday.strftime("%d.%m")]
    assert so_texts[:2] == ["So", sunday.strftime("%d.%m")]
    assert any(t.startswith("1:00") for t in mo_texts)
    assert any(t.startswith("1:00") for t in so_texts)
    assert _summary_text(wv).startswith("Σ 2:00 h")


def test_week_sums_from_minute_rounded_values(app_instance):
    """Wochensummen aus minutengerundeten Einzelwerten: 3 × 20:20 min → Σ 1:00 h.

    Die Summe der ungerundeten Floats wäre 61,0 min („1:01 h") und wiche damit
    um 1 min von der Summe der drei angezeigten 0:20-Zellwerte ab — genau die
    Falle beim Abgleich mit dem Firmensystem.
    """
    today = datetime.now().replace(hour=9, minute=0, second=0, microsecond=0)
    for i, project in enumerate(("A", "B", "C")):
        start = today + timedelta(hours=i)
        stop = start + timedelta(minutes=20, seconds=20)  # 20:20 → angezeigt „0:20"
        log_start(project=project, name=USER, timestamp=start, conn=app_instance.db_conn)
        log_stop(project=project, name=USER, timestamp=stop, conn=app_instance.db_conn)
    app_instance.name_entry.set(USER)

    week_view = app_instance.week_view
    week_view.refresh()

    for project in ("A", "B", "C"):
        assert f"█ {project} 0:20" in _legend(week_view)
    assert _summary_text(week_view).startswith("Σ 1:00 h")  # nicht 1:01 h
    # Auch die Tageszelle summiert die gerundeten Projektwerte.
    cell = week_view._day_frames[date.today().weekday()]
    assert any(t.startswith("1:00 h") for t in _cell_texts(cell))


def test_week_view_includes_live_session_and_balance(app_instance):
    app = app_instance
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
