"""Monatsübersicht (Modus »Monat« der Wochen-Kachel) + Soll/Saldo-Rechnung.

Auf einen Blick: Monats-Ist/-Soll/-Saldo, laufender Gleitzeit-Saldo, ein
Kalender (Zeile je ISO-KW, Spalten Mo–So + KW-Summe) mit Tagessummen,
fehlenden Arbeitstagen, Abwesenheiten und Übertragen-Status, darunter die
Projektsummen (Klick filtert wie die Legende der Wochenansicht).

Abwesenheiten (Urlaub/Krank/Frei) passen das Soll an
(:func:`utils.effective_day_target`); ein Arbeitstag mit 0 h ohne
Abwesenheit gilt als »fehlt« (vergessen), nicht als Urlaub.

Die Rechen-Helper sind reine Funktionen (testbar ohne Tk). Gerechnet wird
**pro Tag** — Monats- und KW-Saldo summieren nur die Tage im Monat, es gibt
keine Wochen-Überträge über Monatsgrenzen. Daten kommen aus EINEM DB-Scan
(``compute_last_n_days_hours_by_project``), auch für den Gleitzeit-Saldo.
"""

from __future__ import annotations

import calendar
import logging
import time
from datetime import date, datetime, timedelta
from tkinter import Frame, Label, TclError
from tkinter import font as tkfont

from absence_dialog import show_absence_menu
from db_helper import compute_last_n_days_hours_by_project, get_absences_for_range, get_daily_meta_for_range
from ui_widgets import _ToolTip, resolve_project_color
from utils import (
    ABSENCE_LABELS,
    absence_label,
    effective_day_target,
    fmt_days,
    fmt_hours_hm,
    is_holiday,
    parse_time_range,
    round_hours_to_minutes,
    target_hours_for,
)

logger = logging.getLogger(__name__)

BG = "#C0C0C0"
TODAY_BG = "#E8E8E8"
GREEN = "#008000"
RED = "#B00020"
ABSENCE_FG = "#000080"
# Kurzform im Kalender, wenn am Abwesenheitstag auch Zeit erfasst ist.
ABSENCE_SHORT = {"urlaub": "U", "krank": "K", "frei": "F"}
WD_DE = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")
MONTHS_DE = (
    "Januar",
    "Februar",
    "März",
    "April",
    "Mai",
    "Juni",
    "Juli",
    "August",
    "September",
    "Oktober",
    "November",
    "Dezember",
)
# Ende des Arbeitszeitfensters, falls ``remind_window`` nicht lesbar ist.
DEFAULT_DAY_END = (18, 0)
_WEEK_ROWS = 6  # ein Monat überlappt höchstens 6 ISO-Wochen


# ---------------------------------------------------------------------------
# Reine Rechen-Helper
# ---------------------------------------------------------------------------


def fmt_signed_hm(hours: float) -> str:
    """``+1:30 h`` / ``-0:45 h`` — ASCII-Minus (MS Sans Serif)."""
    sign = "-" if round(hours * 60) < 0 else "+"
    return sign + fmt_hours_hm(abs(hours))


def day_end_reached(cfg: dict, now: datetime) -> bool:
    """True, wenn ``now`` nach dem Ende des Arbeitszeitfensters liegt."""
    window = parse_time_range(str(cfg.get("remind_window", "") or ""))
    eh, em = window[1] if window else DEFAULT_DAY_END
    return now.hour * 60 + now.minute >= eh * 60 + em


def effective_target(d: date, ist: float, cfg: dict, now: datetime, absence=None) -> float:
    """Gezähltes Soll für Tag ``d`` (Feiertage = 0, Zukunft = 0).

    ``absence``: ``(kind, fraction[, note])`` oder None — Urlaub/Krank senken
    das Soll (siehe :func:`utils.effective_day_target`).

    Heute zählt das volle Soll erst, wenn das Arbeitszeitfenster
    (``remind_window``-Ende, Default 18:00) vorbei ist oder das Ist das
    Tagessoll erreicht. Vorher zählt als Soll genau das bisherige Ist: der Tag
    trägt dann 0 zum Saldo bei — weder künstlich im Minus (volles Soll) noch
    im Plus (Ist ohne Soll).
    """
    today = now.date()
    if d > today:
        return 0.0
    target = effective_day_target(d, cfg, absence)
    if d < today or target <= 0:
        return target
    if ist >= target or day_end_reached(cfg, now):
        return target
    return max(ist, 0.0)


def month_weeks(year: int, month: int) -> list[list[date]]:
    """ISO-Wochen (Mo–So), die den Monat überlappen — 4 bis 6 Zeilen à 7 Tage."""
    first = date(year, month, 1)
    last = date(year, month, calendar.monthrange(year, month)[1])
    start = first - timedelta(days=first.weekday())
    end = last + timedelta(days=6 - last.weekday())
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    return [days[i : i + 7] for i in range(0, len(days), 7)]


def compute_month(
    year: int,
    month: int,
    hours: dict[str, dict[str, float]],
    meta: dict[tuple[str, str], dict],
    cfg: dict,
    now: datetime,
    absences: dict[str, tuple] | None = None,
    project_filter: str | None = None,
) -> dict:
    """Kennzahlen der Monatsübersicht aus minutengerundeten Tagesdaten.

    ``hours``: ``{YYYY-MM-DD: {project: hours}}`` (fehlende Tage = 0).
    ``meta``: ``{(project, YYYY-MM-DD): {transferred, ...}}``.
    ``absences``: ``{YYYY-MM-DD: (kind, fraction[, note])}`` — passt das Soll
    an; ein Tag mit Abwesenheit »fehlt« nie.
    ``project_filter``: Ist/Tagessummen/``open`` nur dieses Projekts (Legenden-
    Filter); Soll/Saldo und ``projects`` rechnen weiter über alle Projekte
    (die Oberfläche blendet Soll/Saldo bei aktivem Filter aus).

    Rückgabe: ``days`` ({date: info}), ``weeks`` (Liste je Kalenderzeile),
    Monats-``ist``/``soll``/``saldo``, ``projects`` ({project: hours}),
    ``open`` (Anzahl nicht übertragener Projekt-Tage im Monat) und
    ``absence_days`` ({kind: Summe der Tagesanteile im Monat}).
    """
    today = now.date()
    absences = absences or {}
    h_country = cfg.get("holiday_country") or "DE"
    h_subdiv = cfg.get("holiday_subdiv") or None
    days: dict[date, dict] = {}
    weeks: list[dict] = []
    month_ist = month_soll = month_saldo = 0.0
    projects: dict[str, float] = {}
    absence_days: dict[str, float] = {}
    open_count = 0
    for week in month_weeks(year, month):
        w_ist = w_soll = w_saldo = 0.0
        w_counted = False
        for d in week:
            iso = d.strftime("%Y-%m-%d")
            by_all = hours.get(iso, {})
            by_proj = {p: h for p, h in by_all.items() if p == project_filter} if project_filter else by_all
            ist = sum(by_proj.values())
            ist_all = sum(by_all.values())
            in_month = d.month == month
            absence = absences.get(iso)
            base_target = target_hours_for(d, cfg)
            target = effective_day_target(d, cfg, absence)
            soll = effective_target(d, ist_all, cfg, now, absence)
            done = {p for p in by_proj if meta.get((p, iso), {}).get("transferred")}
            transferred = bool(by_proj) and len(done) == len(by_proj)
            info = {
                "iso": iso,
                "in_month": in_month,
                "future": d > today,
                "ist": ist,
                "target": target,
                "soll": soll,
                "projects": by_proj,
                "transferred": transferred,
                "done": done,
                # 0 h an einem Arbeitstag ohne Abwesenheit = vergessen, nicht Urlaub.
                "missing": d < today and base_target > 0 and ist_all <= 0 and not absence,
                "holiday": is_holiday(d, country=h_country, subdiv=h_subdiv),
                "absence": absence,
            }
            days[d] = info
            if not in_month:
                continue
            w_ist += ist
            month_ist += ist
            for p, h in by_all.items():
                projects[p] = projects.get(p, 0.0) + h
            if absence:
                absence_days[absence[0]] = absence_days.get(absence[0], 0.0) + float(absence[1])
            open_count += len(by_proj) - len(done)
            if d <= today:
                w_counted = True
                w_soll += soll
                w_saldo += ist_all - soll
                month_soll += soll
                month_saldo += ist_all - soll
        weeks.append(
            {
                "kw": week[0].isocalendar()[1],
                "monday": week[0],
                "ist": w_ist,
                "soll": w_soll,
                "saldo": w_saldo if w_counted else None,
            }
        )
    return {
        "days": days,
        "weeks": weeks,
        "ist": month_ist,
        "soll": month_soll,
        "saldo": month_saldo,
        "projects": projects,
        "open": open_count,
        "absence_days": absence_days,
    }


def missing_workdays(
    hours_by_day: dict[str, float],
    absences: dict,
    cfg: dict,
    start: date,
    today: date,
    first_day: date | None = None,
) -> list[tuple[date, bool]]:
    """Vergangene Arbeitstage ``start..gestern`` ohne Eintrag und ohne Abwesenheit.

    ``hours_by_day``: ``{iso: Stunden}`` (darf heute enthalten — zählt als
    »später gearbeitet«). Tage vor ``first_day`` (erster Eintrag überhaupt)
    zählen nicht. Liefert ``[(tag, mitten_in_der_woche)]``: mitten in der Woche
    heißt, dass in derselben ISO-Woche davor UND danach gearbeitet wurde —
    dann ist »vergessen« sehr wahrscheinlich (kein Brückentag/Kurzurlaub).
    """
    worked = {date.fromisoformat(iso) for iso, h in hours_by_day.items() if h > 0}
    out: list[tuple[date, bool]] = []
    d = start
    while d < today:
        iso = d.isoformat()
        if (
            (first_day is None or d >= first_day)
            and target_hours_for(d, cfg) > 0
            and hours_by_day.get(iso, 0.0) <= 0
            and not absences.get(iso)
        ):
            week = d.isocalendar()[:2]
            same_week = [w for w in worked if w.isocalendar()[:2] == week and w <= today]
            midweek = any(w < d for w in same_week) and any(w > d for w in same_week)
            out.append((d, midweek))
        d += timedelta(days=1)
    return out


def parse_balance_start(cfg: dict) -> date | None:
    """Startdatum des Gleitzeit-Saldos aus der Config (``""`` = aus)."""
    raw = str(cfg.get("balance_start_date", "") or "").strip()
    if not raw:
        return None
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        return None


def gleitzeit_balance(
    hours: dict[str, dict[str, float]],
    start: date,
    start_hours: float,
    cfg: dict,
    now,
    absences: dict[str, tuple] | None = None,
) -> float:
    """Gleitzeit = Anfangssaldo + Σ (Ist − gezähltes Soll) von ``start`` bis heute.

    Urlaub/Krank senken das Soll, ``frei`` (Gleittag) nicht — der Saldo sinkt.
    """
    absences = absences or {}
    total = float(start_hours or 0.0)
    d = start
    today = now.date()
    while d <= today:
        iso = d.strftime("%Y-%m-%d")
        ist = sum(hours.get(iso, {}).values())
        total += ist - effective_target(d, ist, cfg, now, absences.get(iso))
        d += timedelta(days=1)
    return total


def load_rounded_hours(app, name: str, first: date, last: date) -> dict[str, dict[str, float]]:
    """``{iso: {project: hours}}`` für ``first..last`` aus EINEM DB-Scan.

    Laufende Sitzung (heute) inkl.; jeder (Projekt, Tag)-Wert minutengenau
    gerundet — Summen entsprechen damit exakt den angezeigten H:MM-Werten
    (gleiche Regel wie Wochenansicht und KW-Report).
    """
    n = (last - first).days + 1
    rows = compute_last_n_days_hours_by_project(app.db_conn, name, n=n, end_date=last)
    out = {iso: dict(by_proj) for iso, by_proj in rows}
    live_project = app._running_project()
    if live_project:
        today_iso = datetime.now().date().strftime("%Y-%m-%d")
        if today_iso in out:
            live_h = max(0.0, time.time() - app._live_segment_start_today()) / 3600
            out[today_iso][live_project] = out[today_iso].get(live_project, 0.0) + live_h
    return {iso: {p: rh for p, h in by.items() if (rh := round_hours_to_minutes(h)) > 0} for iso, by in out.items()}


# ---------------------------------------------------------------------------
# Tooltip-/Breiten-Helper (auch von der Wochenansicht genutzt)
# ---------------------------------------------------------------------------


def attach_tip(widget, tip: _ToolTip) -> None:
    """Zusätzliches Widget teilt sich einen (persistenten) Tooltip.

    Nur für Widgets, die mit dem nächsten Refresh zerstört werden oder einmalig
    gebunden werden — sonst akkumulieren die add="+"-Bindings.
    """
    widget.bind("<Enter>", tip._schedule, add="+")
    widget.bind("<Leave>", tip._hide, add="+")


_MEASURE_CACHE: dict[tuple[str, str], int] = {}


def text_width(fnt, text: str) -> int:
    """``fnt.measure(text)`` mit Cache — ein Measure kostet unter Linux ~2 ms
    (Fontconfig), und die Legende misst bei jedem 30-s-Refresh dieselben Texte."""
    key = (str(fnt), text)
    width = _MEASURE_CACHE.get(key)
    if width is None:
        if len(_MEASURE_CACHE) > 2000:
            _MEASURE_CACHE.clear()
        width = _MEASURE_CACHE[key] = fnt.measure(text)
    return width


def fit_count(texts: list[str], fnt, available: int, pad: int = 12, reserve: int = 0) -> int:
    """Wie viele ``texts`` (in Reihenfolge) passen in ``available`` Pixel?

    ``pad`` = Abstand nach dem Label (8) + Label-Innenrand/-Rahmen (4).
    ``reserve`` hält Platz für ein »+n«-Label frei, falls nicht alles passt.
    ``available <= 1`` (noch nicht gelayoutet) → alles anzeigen.
    """
    if available <= 1:
        return len(texts)
    widths = [text_width(fnt, t) + pad for t in texts]
    if sum(widths) <= available:
        return len(texts)
    used = 0
    for i, w in enumerate(widths):
        if used + w > available - reserve:
            return i
        used += w
    return len(texts)


# ---------------------------------------------------------------------------
# Widget
# ---------------------------------------------------------------------------


class MonthView:
    """Kalender-Raster des Monatsmodus; Widgets werden einmal gebaut und pro
    Refresh nur umkonfiguriert (keine Binding-Akkumulation, schnell)."""

    def __init__(self, week_view, parent: Frame):
        self.wv = week_view
        self.app = week_view.app
        self.frame = Frame(parent, bg=BG)
        self.stats: dict | None = None
        self.balance: float | None = None
        self._cell_dates: list[list[date | None]] = [[None] * 7 for _ in range(_WEEK_ROWS)]
        # Alle Monatstage (auch Zukunft) für das Kontextmenü »Abwesenheit«.
        self._cell_days: list[list[date | None]] = [[None] * 7 for _ in range(_WEEK_ROWS)]
        self._absences: dict[str, tuple] = {}
        self._week_mondays: list[date | None] = [None] * _WEEK_ROWS

        # Fußzeilen zuerst packen (side="bottom"): bei wenig Höhe schrumpft das
        # Kalender-Raster, Monats-Saldo und Gleitzeit bleiben sichtbar.
        # Fußzeile 1 (unten): Monat Ist/Soll/Saldo (+ Gleitzeit), rechtsbündig.
        line1 = Frame(self.frame, bg=BG)
        line1.pack(side="bottom", fill="x")
        foot_font = ("MS Sans Serif", 8, "bold")
        self._gleit_lbl = Label(line1, text="", bg=BG, fg="#404040", font=foot_font)
        self._gleit_lbl.pack(side="right")
        self._saldo_lbl = Label(line1, text="", bg=BG, fg="#404040", font=foot_font)
        self._saldo_lbl.pack(side="right")
        self._month_lbl = Label(line1, text="", bg=BG, fg="#404040", font=foot_font)
        self._month_lbl.pack(side="right")
        self._month_tip = _ToolTip(line1, "")
        for w in (self._month_lbl, self._saldo_lbl):
            attach_tip(w, self._month_tip)
        self._gleit_tip = _ToolTip(self._gleit_lbl, "")
        # Links: Abwesenheiten im Monat (»Urlaub 2 Tage · Krank 1 Tag«).
        self._abs_lbl = Label(line1, text="", bg=BG, fg=ABSENCE_FG, font=foot_font)
        self._abs_lbl.pack(side="left")
        self._abs_tip = _ToolTip(self._abs_lbl, "")

        # Fußzeile 2 (darüber): Projektsummen (gekürzt, volle Liste im Tooltip) + »n offen«.
        line2 = Frame(self.frame, bg=BG)
        line2.pack(side="bottom", fill="x", pady=(3, 0))
        self._open_lbl = Label(line2, text="", bg=BG, fg="#404040", font=foot_font)
        self._open_lbl.pack(side="right")
        self._open_tip = _ToolTip(self._open_lbl, "")
        self._proj_frame = Frame(line2, bg=BG)
        self._proj_frame.pack(side="left", fill="x", expand=True)
        self._proj_tip = _ToolTip(self._proj_frame, "")
        self._proj_font = tkfont.Font(font=foot_font)

        grid = Frame(self.frame, bg=BG)
        grid.pack(side="top", fill="both", expand=True)
        self._grid = grid
        for col in range(8):
            grid.grid_columnconfigure(col, weight=1, uniform="day" if col < 7 else None)
        # KW-Spalte doppelt so breit: »KW 49 38:30 +1:30« in einer Zeile.
        grid.grid_columnconfigure(7, weight=2)

        hdr_font = ("MS Sans Serif", 8, "bold")
        for col, wd in enumerate((*WD_DE, "KW")):
            Label(grid, text=wd, bg=BG, fg="#888888" if col in (5, 6) else "#404040", font=hdr_font).grid(
                row=0, column=col, sticky="ew"
            )

        self._cells: list[list[dict]] = []
        self._week_cells: list[dict] = []
        for r in range(_WEEK_ROWS):
            grid.grid_rowconfigure(r + 1, weight=1)
            row_cells = []
            for c in range(7):
                cell = Frame(grid, bg=BG, borderwidth=0)
                cell.grid(row=r + 1, column=c, sticky="nsew", padx=1, pady=1)
                num = Label(cell, text="", bg=BG, fg="#000000", font=("MS Sans Serif", 7))
                num.pack(side="left", padx=(2, 0))
                total = Label(cell, text="", bg=BG, fg="#000000", font=("MS Sans Serif", 8, "bold"))
                total.pack(side="right", padx=(0, 2))
                # Abwesenheits-Kurzform (»½U«), nur wenn am Tag auch Zeit erfasst ist.
                absl = Label(cell, text="", bg=BG, fg=ABSENCE_FG, font=("MS Sans Serif", 7))
                absl.pack(side="right")
                tip = _ToolTip(cell, "")
                for w in (num, total, absl):
                    attach_tip(w, tip)
                for w in (cell, num, total, absl):
                    w.bind("<Button-1>", lambda _e, rr=r, cc=c: self._on_day_click(rr, cc))
                    w.bind("<Button-3>", lambda e, rr=r, cc=c: self._on_day_menu(rr, cc, e))
                row_cells.append({"frame": cell, "num": num, "total": total, "abs": absl, "tip": tip})
            self._cells.append(row_cells)

            wk = Frame(grid, bg=BG, borderwidth=0, cursor="hand2")
            wk.grid(row=r + 1, column=7, sticky="nsew", padx=(4, 1), pady=1)
            kw_lbl = Label(wk, text="", bg=BG, fg="#404040", font=("MS Sans Serif", 7), cursor="hand2")
            kw_lbl.pack(side="left", padx=(2, 0))
            saldo_lbl = Label(wk, text="", bg=BG, fg="#404040", font=("MS Sans Serif", 8), cursor="hand2")
            saldo_lbl.pack(side="right", padx=(0, 2))
            sum_lbl = Label(wk, text="", bg=BG, fg="#000000", font=("MS Sans Serif", 8, "bold"), cursor="hand2")
            sum_lbl.pack(side="right", padx=(0, 2))
            wtip = _ToolTip(wk, "")
            for w in (kw_lbl, sum_lbl, saldo_lbl):
                attach_tip(w, wtip)
            for w in (wk, kw_lbl, sum_lbl, saldo_lbl):
                w.bind("<Button-1>", lambda _e, rr=r: self._on_week_click(rr))
            self._week_cells.append({"frame": wk, "kw": kw_lbl, "sum": sum_lbl, "saldo": saldo_lbl, "tip": wtip})

    # ------------------------------------------------------------------
    def _on_day_click(self, r: int, c: int) -> None:
        d = self._cell_dates[r][c]
        self._cells[r][c]["tip"]._hide()
        if d is not None:
            self.app.open_transfer_view(d)

    def _on_day_menu(self, r: int, c: int, event) -> None:
        """Rechtsklick auf einen Monatstag: Abwesenheit eintragen/entfernen."""
        d = self._cell_days[r][c]
        self._cells[r][c]["tip"]._hide()
        if d is not None:
            show_absence_menu(self.app, self.frame, event, d, self._absences.get(d.strftime("%Y-%m-%d")))

    def _on_week_click(self, r: int) -> None:
        monday = self._week_mondays[r]
        self._week_cells[r]["tip"]._hide()
        if monday is not None:
            self.wv.show_week_of(monday)

    def _clear(self) -> None:
        self.stats = None
        self.balance = None
        self._absences = {}
        for r in range(_WEEK_ROWS):
            self._week_mondays[r] = None
            for c in range(7):
                self._cell_dates[r][c] = None
                self._cell_days[r][c] = None
                cell = self._cells[r][c]
                for key in ("num", "total", "abs"):
                    cell[key].config(text="")
                cell["tip"].set_text("")
            wk = self._week_cells[r]
            for key in ("kw", "sum", "saldo"):
                wk[key].config(text="")
            wk["tip"].set_text("")
        for lbl in (self._month_lbl, self._saldo_lbl, self._gleit_lbl, self._open_lbl, self._abs_lbl):
            lbl.config(text="")
        for tip in (self._month_tip, self._gleit_tip, self._open_tip, self._proj_tip, self._abs_tip):
            tip.set_text("")
        for child in self._proj_frame.winfo_children():
            child.destroy()

    def refresh(self, year: int, month: int) -> None:
        """Rendert den Monat ``year``/``month`` (ein DB-Scan, max. 42 Tage + Gleitzeit).

        Abwesenheiten kommen aus EINEM Query über denselben Zeitraum (inkl.
        Gleitzeit-Start). Ein aktiver Legenden-Filter der Wochenansicht
        (``filter_project``) gilt auch hier: Tages-/KW-/Monatssummen nur für
        das Projekt, Soll/Saldo/Gleitzeit ausgeblendet.
        """
        app = self.app
        self._clear()
        if not app.db_conn:
            return
        name = app._get_name_silent()
        if not name:
            return
        cfg = app.config
        now = datetime.now()
        today = now.date()
        weeks = month_weeks(year, month)
        first, last = weeks[0][0], weeks[-1][-1]
        bal_start = parse_balance_start(cfg)
        if bal_start is not None and bal_start > today:
            bal_start = None
        if bal_start is not None:
            first = min(first, bal_start)
            last = max(last, today)
        try:
            hours = load_rounded_hours(app, name, first, last)
        except Exception as e:  # noqa: BLE001
            logger.warning("Monatsübersicht konnte nicht berechnet werden: %s", e)
            return
        absences = get_absences_for_range(app.db_conn, name, first, last, with_note=True)
        self._absences = absences
        fp = self.wv.filter_project
        month_isos = [d.strftime("%Y-%m-%d") for w in weeks for d in w if d.month == month]
        meta = get_daily_meta_for_range(app.db_conn, name, month_isos)
        stats = compute_month(year, month, hours, meta, cfg, now, absences=absences, project_filter=fp)
        self.stats = stats
        if bal_start is not None and fp is None:
            self.balance = gleitzeit_balance(
                hours, bal_start, float(cfg.get("balance_start_hours", 0.0)), cfg, now, absences=absences
            )

        for r in range(_WEEK_ROWS):
            visible = r < len(weeks)
            for c in range(7):
                frame = self._cells[r][c]["frame"]
                if visible:
                    frame.grid()
                else:
                    frame.grid_remove()
            if visible:
                self._week_cells[r]["frame"].grid()
            else:
                self._week_cells[r]["frame"].grid_remove()

        for r, week in enumerate(weeks):
            for c, d in enumerate(week):
                self._render_day(r, c, d, stats["days"][d], today)
            self._render_week(r, stats["weeks"][r], MONTHS_DE[month - 1], filtered=fp is not None)
        self._render_footer(stats, month, bal_start)

    def _render_day(self, r: int, c: int, d: date, info: dict, today: date) -> None:
        cell = self._cells[r][c]
        frame, num, total, absl, tip = cell["frame"], cell["num"], cell["total"], cell["abs"], cell["tip"]
        is_today = d == today
        bg = TODAY_BG if is_today else BG
        frame.config(bg=bg, relief="sunken" if is_today else "flat", borderwidth=1 if is_today else 0)
        for w in (num, total, absl):
            w.config(bg=bg)
        absl.config(text="")
        if not info["in_month"]:
            num.config(text=str(d.day), fg="#B0B0B0")
            total.config(text="")
            for w in (frame, num, total, absl):
                w.config(cursor="")
            return
        self._cell_days[r][c] = d
        if info["holiday"]:
            fg = "#CC4444"
        elif d.weekday() >= 5:
            fg = "#888888"
        else:
            fg = "#000000"
        num.config(text=str(d.day), fg=fg)
        clickable = d <= today
        for w in (frame, num, total, absl):
            w.config(cursor="hand2" if clickable else "")
        if clickable:
            self._cell_dates[r][c] = d
        app = self.app
        ist = info["ist"]
        absence = info["absence"]
        if info["missing"]:
            total.config(text="fehlt", fg=RED)
        elif ist > 0:
            text = app._fmt_hours_hm(ist).removesuffix(" h") + (" ✓" if info["transferred"] else "")
            total.config(text=text, fg=GREEN if info["transferred"] else fg)
            if absence:
                half = "½" if float(absence[1]) < 1.0 else ""
                absl.config(text=half + ABSENCE_SHORT.get(absence[0], "?"))
        elif absence:
            total.config(text=absence_label(absence), fg=ABSENCE_FG)
        else:
            total.config(text="")
        lines = [f"{WD_DE[d.weekday()]} {d.strftime('%d.%m.%Y')}"]
        if info["holiday"]:
            lines[0] += " (Feiertag)"
        if absence:
            note = absence[2] if len(absence) > 2 else ""
            lines.append(f"Abwesend: {absence_label(absence)}" + (f" ({note})" if note else ""))
        if clickable:
            lines.append(f"Ist {fmt_hours_hm(ist)} · Soll {fmt_hours_hm(info['target'])}")
        if info["missing"]:
            lines.append("Arbeitstag ohne erfasste Zeit")
        for proj, hrs in sorted(info["projects"].items(), key=lambda kv: (-kv[1], kv[0])):
            mark = " ✓" if proj in info["done"] else ""
            lines.append(f"  {proj}: {fmt_hours_hm(hrs)}{mark}")
        if clickable:
            lines.append("Klick: Übertragen-Ansicht für diesen Tag")
        lines.append("Rechtsklick: Abwesenheit eintragen/entfernen")
        tip.set_text("\n".join(lines))

    def _render_week(self, r: int, wk: dict, month_name: str, filtered: bool = False) -> None:
        cells = self._week_cells[r]
        self._week_mondays[r] = wk["monday"]
        cells["kw"].config(text=f"KW {wk['kw']}")
        cells["sum"].config(text=fmt_hours_hm(wk["ist"]).removesuffix(" h") if wk["ist"] > 0 else "")
        saldo = wk["saldo"]
        if filtered or saldo is None or (wk["soll"] <= 0 and wk["ist"] <= 0):
            cells["saldo"].config(text="")
            tip = f"KW {wk['kw']}: Ist {fmt_hours_hm(wk['ist'])}"
        else:
            cells["saldo"].config(
                text=fmt_signed_hm(saldo).removesuffix(" h"), fg=GREEN if round(saldo * 60) >= 0 else RED
            )
            tip = (
                f"KW {wk['kw']} (nur Tage im {month_name}): Ist {fmt_hours_hm(wk['ist'])}"
                f" · Soll {fmt_hours_hm(wk['soll'])} · Saldo {fmt_signed_hm(saldo)}"
            )
        cells["tip"].set_text(tip + "\nKlick: Wochenansicht dieser KW")

    def _render_absences(self, absence_days: dict[str, float], month_name: str) -> None:
        """Fußzeile links: »Urlaub 2 Tage · Krank 1 Tag« (nur Arten mit Tagen)."""
        kinds = [k for k in ("urlaub", "krank", "frei") if absence_days.get(k)]
        if not kinds:
            return
        parts = [f"{ABSENCE_LABELS[k]} {fmt_days(absence_days[k])}" for k in kinds]
        self._abs_lbl.config(text=" · ".join(parts))
        self._abs_tip.set_text(
            f"Abwesenheiten im {month_name} (Arbeitstage)\n"
            "Urlaub/Krank senken das Soll, Frei (Gleittag) nicht.\n"
            "Rechtsklick auf einen Tag: eintragen/entfernen"
        )

    def _render_footer(self, stats: dict, month: int, bal_start: date | None) -> None:
        app = self.app
        fp = self.wv.filter_project
        month_name = MONTHS_DE[month - 1]
        if fp is not None:
            # Gefiltert: nur das Ist des Projekts — Soll/Saldo/Gleitzeit gelten
            # für alle Projekte und sind ausgeblendet (wie in der Wochenansicht).
            self._month_lbl.config(text=f"Monat · {fp}: Ist {fmt_hours_hm(stats['ist'])}")
            self._month_tip.set_text("Gefiltert auf ein Projekt: Soll, Saldo und Gleitzeit ausgeblendet.")
        else:
            saldo = stats["saldo"]
            self._month_lbl.config(
                text=f"Monat: Ist {fmt_hours_hm(stats['ist'])} · Soll {fmt_hours_hm(stats['soll'])} · "
            )
            self._saldo_lbl.config(text=f"Saldo {fmt_signed_hm(saldo)}", fg=GREEN if round(saldo * 60) >= 0 else RED)
            self._month_tip.set_text(
                "Soll bis heute laut Einstellungen › Erfassung (Feiertage = 0, Urlaub/Krank abgezogen).\n"
                "Heute geht erst nach Ende des Arbeitszeitfensters oder bei erreichtem Tagessoll in den Saldo ein.\n"
                "Saldo je Tag gerechnet; Ist inkl. laufender Sitzung."
            )
        if self.balance is not None and bal_start is not None:
            bal = self.balance
            self._gleit_lbl.config(
                text=f"   Gleitzeit: {fmt_signed_hm(bal)}", fg=GREEN if round(bal * 60) >= 0 else RED
            )
            start_h = float(app.config.get("balance_start_hours", 0.0) or 0.0)
            self._gleit_tip.set_text(
                f"Gleitzeit-Saldo seit {bal_start.strftime('%d.%m.%Y')} bis heute\n"
                f"inkl. Anfangssaldo {fmt_signed_hm(start_h)} (Einstellungen › Erfassung)"
            )
        self._render_absences(stats["absence_days"], month_name)

        # Projektsummen: so viele wie passen (Filterprojekt, dann größte zuerst),
        # Rest als »+n«. Klick filtert wie die Legende der Wochenansicht.
        totals = dict(stats["projects"])
        if fp is not None:
            totals.setdefault(fp, 0.0)
        projects = sorted(totals.items(), key=lambda kv: (kv[0] != fp, -kv[1], kv[0]))
        if projects:
            colors = self.wv._ensure_project_colors([p for p, _ in projects])
            texts = [f"█ {p} {app._fmt_hours_hm(h).removesuffix(' h')}" for p, h in projects]
            avail = self.wv.content_width()
            if avail > 1:
                n_open = stats["open"]
                open_text = f"{n_open} offen" if n_open else "alles übertragen ✓"
                avail -= text_width(self._proj_font, open_text) + 12
            n = fit_count(texts, self._proj_font, avail, reserve=text_width(self._proj_font, "+99") + 8)
            for (proj, _h), text in zip(projects[:n], texts[:n], strict=True):
                color = colors.get(proj) or resolve_project_color(app.config, proj)
                lbl = Label(
                    self._proj_frame,
                    text=text,
                    bg=BG,
                    fg=color if (fp is None or proj == fp) else "#909090",
                    font=("MS Sans Serif", 8, "bold"),
                    cursor="hand2",
                    relief="sunken" if proj == fp else "flat",
                    borderwidth=1 if proj == fp else 0,
                )
                lbl.pack(side="left", padx=(0, 8))
                lbl.bind("<Button-1>", lambda _e, p=proj: self.wv.toggle_filter(p))
                attach_tip(lbl, self._proj_tip)
            if n < len(projects):
                more = Label(
                    self._proj_frame,
                    text=f"+{len(projects) - n}",
                    bg=BG,
                    fg="#404040",
                    font=("MS Sans Serif", 8, "bold"),
                )
                more.pack(side="left")
                attach_tip(more, self._proj_tip)
            full = [f"{p}: {fmt_hours_hm(h)}" for p, h in projects]
            hint = f"Klick auf »{fp}«: wieder alle Projekte" if fp else "Klick auf ein Projekt: Monat filtern"
            self._proj_tip.set_text(f"Projekte im {month_name}:\n" + "\n".join(full) + "\n" + hint)
            n_open = stats["open"]
            if n_open:
                self._open_lbl.config(text=f"{n_open} offen", fg=RED)
                noun = "Projekt-Tag" if n_open == 1 else "Projekt-Tage"
                self._open_tip.set_text(f"{n_open} {noun} in diesem Monat noch nicht übertragen")
            else:
                self._open_lbl.config(text="alles übertragen ✓", fg=GREEN)
                self._open_tip.set_text("Alle Zeiten dieses Monats sind als übertragen markiert")


def safe_winfo_containing(widget):
    """Widget unter dem Mauszeiger (oder None, z. B. über fremden Fenstern)."""
    try:
        return widget.winfo_containing(widget.winfo_pointerx(), widget.winfo_pointery())
    except (KeyError, TclError):
        return None
