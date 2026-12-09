"""Fenster »Wochenprognose« und optionaler KI-Wochenplan.

Prognose: aktuelle und nächste ISO-Woche, je Tag Ist / Prognose / Soll,
darunter die erwarteten Wochenstunden je Projekt. Methode siehe
:mod:`forecast` (Median der letzten 8 abgeschlossenen Wochen).

KI-Wochenplan: sendet NUR aggregierte Zahlen (Soll, Prognose, Ø je Projekt),
Notiz-Stichpunkte nur per Haken (Standard aus). Der exakte Text wird vor
dem Senden angezeigt; das Ergebnis wird nur angezeigt/kopiert, nie gespeichert.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from tkinter import BooleanVar, Button, Checkbutton, Frame, Label, Text, Toplevel, messagebox

import ai_assist
import forecast
from db_helper import get_absences_for_range
from ui_widgets import _ToolTip, resolve_project_color
from utils import absence_label, fmt_hours_hm

logger = logging.getLogger(__name__)

_BG = "#C0C0C0"
_LBL = {"bg": _BG, "fg": "black", "font": ("MS Sans Serif", 10)}
_BTN = {"bg": "#D4D0C8", "fg": "black", "font": ("MS Sans Serif", 9), "relief": "raised", "borderwidth": 2}
_TOP_PROJECTS = 6


def _hm(hours: float) -> str:
    return fmt_hours_hm(hours).removesuffix(" h")


def _signed(hours: float) -> str:
    return ("+" if round(hours * 60) >= 0 else "-") + _hm(abs(hours))


def live_hours_today(app) -> dict[str, float]:
    """Laufender Anteil heute ``{Projekt: Stunden}`` (wie die Wochenansicht)."""
    if not app.timer_running or app._break_active:
        return {}
    project = app._running_project()
    if not project:
        return {}
    return {project: max(0.0, time.time() - app._live_segment_start_today()) / 3600}


class ForecastDialog:
    """Nicht-modales Fenster »Wochenprognose« (aktuelle / nächste Woche)."""

    def __init__(self, app):
        self.app = app
        self.offset = 0  # 0 = aktuelle Woche, 1 = nächste
        self.fc: dict | None = None
        win = Toplevel(app.master)
        self.win = win
        win.title("Wochenprognose")
        win.configure(bg=_BG)
        win.withdraw()
        win.transient(app.master)
        win.bind("<Escape>", lambda _e: win.destroy())

        nav = Frame(win, bg=_BG)
        nav.pack(fill="x", padx=8, pady=(8, 4))
        self._btn_prev = Button(nav, text="‹", width=3, command=lambda: self._step(-1), **_BTN)
        self._btn_prev.pack(side="left")
        self._title = Label(nav, text="", bg=_BG, fg="#000080", font=("MS Sans Serif", 10, "bold"), width=40)
        self._title.pack(side="left", padx=6)
        self._btn_next = Button(nav, text="›", width=3, command=lambda: self._step(1), **_BTN)
        self._btn_next.pack(side="left")

        self._table = Frame(win, bg=_BG, relief="sunken", borderwidth=2, padx=6, pady=4)
        self._table.pack(fill="x", padx=8, pady=4)
        Label(win, text="Erwartet je Projekt (Woche):", bg=_BG, fg="#404040", font=("MS Sans Serif", 8, "bold")).pack(
            anchor="w", padx=8, pady=(4, 0)
        )
        self._projects = Frame(win, bg=_BG, relief="sunken", borderwidth=2, padx=6, pady=4)
        self._projects.pack(fill="x", padx=8, pady=(0, 4))

        self._sum = Label(win, text="", bg=_BG, fg="black", font=("MS Sans Serif", 9, "bold"), anchor="w")
        self._sum.pack(fill="x", padx=8)
        self._note = Label(win, text="", bg=_BG, fg="#404040", font=("MS Sans Serif", 8), anchor="w", justify="left")
        self._note.pack(fill="x", padx=8)

        bar = Frame(win, bg=_BG)
        bar.pack(fill="x", padx=8, pady=8)
        self._btn_ai = Button(bar, text="Wochenplan (KI)...", command=self._ai_plan, **_BTN)
        self._btn_ai.pack(side="left")
        self._ai_tip = _ToolTip(self._btn_ai, "")
        Button(bar, text="Schließen", command=win.destroy, **_BTN).pack(side="right")

        self.render()
        win.update_idletasks()
        w, h = max(420, win.winfo_reqwidth()), win.winfo_reqheight()
        x = app.master.winfo_x() + (app.master.winfo_width() - w) // 2
        y = max(0, app.master.winfo_y() + 60)
        win.geometry(f"+{x}+{y}")
        win.minsize(w, h)
        win.deiconify()

    # ------------------------------------------------------------------
    def _step(self, delta: int) -> None:
        new = self.offset + delta
        if new in (0, 1):
            self.offset = new
            self.render()

    def compute(self) -> dict | None:
        app = self.app
        name = app._get_name_silent()
        if not app.db_conn or not name:
            return None
        today = datetime.now().date()
        self.history = forecast.load_history(app.db_conn, name, today)
        monday = forecast.week_monday(today) + timedelta(weeks=self.offset)
        # Abwesenheiten für Fenster + Zielwoche (auch geplanter Urlaub) — ein Query.
        first = forecast.history_days(today)[0]
        absences = get_absences_for_range(app.db_conn, name, first, monday + timedelta(days=6))
        return forecast.build_forecast(
            self.history, app.config, monday, today, live=live_hours_today(app), absences=absences
        )

    def render(self) -> None:
        for frame in (self._table, self._projects):
            for child in frame.winfo_children():
                child.destroy()
        self._btn_prev.config(state="normal" if self.offset > 0 else "disabled")
        self._btn_next.config(state="normal" if self.offset < 1 else "disabled")
        fc = self.fc = self.compute()
        if fc is None:
            self._title.config(text="Wochenprognose")
            Label(self._table, text="Bitte Benutzer wählen.", **_LBL).grid(row=0, column=0, sticky="w")
            self._sum.config(text="")
            self._note.config(text="")
            self._btn_ai.config(state="disabled")
            return
        monday = fc["monday"]
        kw = monday.isocalendar()[1]
        label = "diese Woche" if fc["current"] else "nächste Woche"
        self._title.config(text=f"KW {kw} · {monday:%d.%m.}–{monday + timedelta(days=6):%d.%m.%Y} ({label})")

        hdr = {"bg": _BG, "fg": "#404040", "font": ("MS Sans Serif", 8, "bold")}
        cols = ("Tag", "Ist", "Prognose", "Soll")
        for col, text in enumerate(cols):
            Label(self._table, text=text, anchor="e" if col else "w", **hdr).grid(
                row=0, column=col, sticky="e" if col else "w", padx=6
            )
        row = 1
        n_samples = 0  # nur angezeigte Tage (Sa/So mit 0-h-Stichproben nicht mitzählen)
        for day in fc["days"]:
            weekend = day["weekday"] >= 5
            if weekend and day["expected"] <= 0 and day["target"] <= 0 and not (day["actual"] or 0) > 0:
                continue
            bold = ("MS Sans Serif", 10, "bold") if day["is_today"] else ("MS Sans Serif", 10)
            fg = "#808080" if day["holiday"] else "black"
            tag = f"{forecast.WEEKDAYS[day['weekday']]} {day['date']:%d.%m.}"
            Label(self._table, text=tag, bg=_BG, fg=fg, font=bold, anchor="w").grid(
                row=row, column=0, sticky="w", padx=6
            )
            ist = "" if day["actual"] is None else _hm(day["actual"])
            Label(self._table, text=ist, bg=_BG, fg=fg, font=bold).grid(row=row, column=1, sticky="e", padx=6)
            if day["holiday"]:
                prog = "Feiertag"
            elif day["method"] == "abwesend":
                prog = absence_label(day["absence"])
            elif day["past"]:
                prog = ""  # vorbei: Ist zählt
            else:
                prog = _hm(day["expected"]) + ("*" if day["method"] == "soll" else "")
            p = Label(self._table, text=prog, bg=_BG, fg="#000080" if not day["holiday"] else fg, font=bold)
            p.grid(row=row, column=2, sticky="e", padx=6)
            # Halber Abwesenheitstag: Prognose halbiert (Hinweis im Tooltip).
            half = f"\n{absence_label(day['absence'])}: Prognose halbiert" if day["absence"] else ""
            if day["method"] == "median":
                n_samples += day["samples"]
                _ToolTip(p, f"Median aus {day['samples']} {forecast.WEEKDAYS[day['weekday']]}-Tagen{half}")
            elif day["method"] == "soll":
                _ToolTip(p, f"Zu wenig Daten ({day['samples']} Tage) — Soll als Schätzung{half}")
            Label(self._table, text=_hm(day["target"]), bg=_BG, fg=fg, font=bold).grid(
                row=row, column=3, sticky="e", padx=6
            )
            row += 1

        projects = list(fc["by_project"].items())
        if not projects:
            Label(self._projects, text="Noch keine Projektdaten.", **_LBL).grid(row=0, column=0, sticky="w")
        shown, rest = projects[:_TOP_PROJECTS], projects[_TOP_PROJECTS:]
        if rest:
            shown.append((f"{len(rest)} weitere", sum(h for _p, h in rest)))
        for i, (proj, hours) in enumerate(shown):
            color = resolve_project_color(self.app.config, proj) if i < _TOP_PROJECTS else "#808080"
            Label(
                self._projects, text=f"█ {proj}", bg=_BG, fg=color, font=("MS Sans Serif", 9, "bold"), anchor="w"
            ).grid(row=i, column=0, sticky="w", padx=3)
            Label(self._projects, text=_hm(hours), bg=_BG, fg="black", font=("MS Sans Serif", 9)).grid(
                row=i, column=1, sticky="e", padx=6
            )

        saldo = fc["saldo"]
        parts = []
        if fc["current"]:
            parts.append(f"Ist bisher {_hm(fc['actual_so_far'])} h")
        parts += [
            f"erwartet {_hm(fc['projected_total'])} h",
            f"Soll {_hm(fc['target_total'])} h",
            f"Saldo erwartet {_signed(saldo)} h",
        ]
        self._sum.config(text="Woche: " + " · ".join(parts), fg="#008000" if round(saldo * 60) >= 0 else "#B00020")
        if fc["enough_data"]:
            note = (
                f"Median der letzten {forecast.WINDOW_WEEKS} Wochen, {n_samples} Tage (ohne Feiertage/Abwesenheiten)."
            )
        else:
            note = "Zu wenig Daten — Prognose = Soll."
        if any(d["method"] == "soll" for d in fc["days"]) and fc["enough_data"]:
            note += "  * = zu wenig Daten, Soll angenommen."
        if fc["current"] and live_hours_today(self.app):
            note += "  Laufende Sitzung ist enthalten."
        if fc["forgotten"]:
            n = fc["forgotten"]
            note += f"\n{n} {'Tag' if n == 1 else 'Tage'} ohne Eintrag ignoriert (weder Zeit noch Abwesenheit)."
        self._note.config(text=note)

        ai_on = bool(self.app.config.get("ai_enabled"))
        self._btn_ai.config(state="normal" if ai_on else "disabled")
        self._ai_tip.set_text(
            "Kurzen Wochenplan per KI vorschlagen (nur Summen, Vorschau vor dem Senden)"
            if ai_on
            else "KI-Assistent ist ausgeschaltet (Einstellungen › Übertragen & KI)"
        )

    def _ai_plan(self) -> None:
        # Frisch rechnen: seit dem Öffnen kann Zeit erfasst oder die DB
        # gewechselt worden sein — Zahlen und Notizen müssen zusammenpassen.
        self.render()
        if self.fc is None:
            return
        app = self.app
        today = datetime.now().date()
        averages = forecast.weekly_project_averages(self.history, today)
        name = app._get_name_silent()
        conn = app.db_conn
        AiPlanDialog(
            app,
            self.fc,
            averages,
            lambda: forecast.recent_notes(conn, name, today) if conn and name else {},
            parent=self.win,
        )


class AiPlanDialog:
    """KI-Wochenplan: Vorschau des gesendeten Texts → Ergebnis (nur kopieren)."""

    def __init__(self, app, fc: dict, averages: dict[str, float], load_notes, parent=None):
        self.app = app
        self.fc = fc
        self.averages = averages
        self._load_notes = load_notes
        self._notes: dict[str, list[str]] | None = None
        parent = parent or app.master
        if not app.config.get("ai_enabled"):
            messagebox.showinfo("KI", "Der KI-Assistent ist ausgeschaltet (Einstellungen › KI).", parent=parent)
            return
        win = Toplevel(parent)
        self.win = win
        win.title("Wochenplan (KI)")
        win.configure(bg=_BG)
        win.withdraw()
        win.transient(parent)
        win.bind("<Escape>", lambda _e: win.destroy())
        cfg = app.config

        self.send_notes = BooleanVar(value=False)
        cb = Checkbutton(
            win,
            text="Stichpunkte der letzten 2 Wochen mitsenden",
            variable=self.send_notes,
            command=self._update_preview,
            bg=_BG,
            activebackground=_BG,
            selectcolor="#FFFFFF",
            font=("MS Sans Serif", 9),
        )
        cb.pack(anchor="w", padx=8, pady=(8, 0))
        _ToolTip(cb, "Aus: es werden nur Stunden-Summen je Projekt gesendet.")
        endpoint = ai_assist.endpoint_for(cfg) or "(keine Adresse)"
        Label(win, text=f"Wird gesendet an {endpoint}:", bg=_BG, fg="#404040", font=("MS Sans Serif", 8)).pack(
            anchor="w", padx=8, pady=(6, 0)
        )
        self.preview = Text(win, height=9, width=64, wrap="word", font=("Courier New", 8), bg="#E8E8E8", fg="#404040")
        self.preview.pack(fill="x", padx=8)
        self._update_preview()

        Label(win, text="Vorschlag:", **_LBL).pack(anchor="w", padx=8, pady=(6, 0))
        self.result = Text(win, height=9, width=64, wrap="word", font=("MS Sans Serif", 10), bg="#FFFFFF", fg="black")
        self.result.pack(fill="x", padx=8)

        bar = Frame(win, bg=_BG)
        bar.pack(fill="x", padx=8, pady=8)
        self.btn_send = Button(bar, text="Senden", command=self._send, **_BTN)
        self.btn_send.pack(side="left")
        self.btn_copy = Button(bar, text="Kopieren", command=self._copy, state="disabled", **_BTN)
        self.btn_copy.pack(side="left", padx=(6, 0))
        Button(bar, text="Schließen", command=win.destroy, **_BTN).pack(side="right")
        self.status = Label(win, text="", bg=_BG, fg="#404040", font=("MS Sans Serif", 8), anchor="w")
        self.status.pack(fill="x", padx=8, pady=(0, 6))
        problem = ai_assist.config_problem(cfg)
        if problem:
            self.status.config(text=problem, fg="#B00020")
            self.btn_send.config(state="disabled")

        win.update_idletasks()
        win.geometry(f"+{parent.winfo_rootx() + 40}+{parent.winfo_rooty() + 40}")
        win.deiconify()

    def user_text(self) -> str:
        notes = None
        if self.send_notes.get():
            if self._notes is None:
                self._notes = self._load_notes() or {}
            notes = self._notes
        return forecast.build_plan_prompt(self.fc, self.averages, notes)

    def _update_preview(self) -> None:
        self.preview.config(state="normal")
        self.preview.delete("1.0", "end")
        self.preview.insert("1.0", self.user_text())
        self.preview.config(state="disabled")

    def _send(self) -> None:
        self.btn_send.config(state="disabled", text="Sende...")
        self.status.config(text="Warte auf Antwort...", fg="#404040")
        ai_assist.complete_async(
            self.app.master, dict(self.app.config), self.user_text(), self._done, system=forecast.PLAN_SYSTEM_PROMPT
        )

    def _done(self, text: str | None, err: str | None) -> None:
        if not self.win.winfo_exists():
            return
        self.btn_send.config(state="normal", text="Neu")
        if err:
            self.status.config(text=err, fg="#B00020")
            return
        self.result.delete("1.0", "end")
        self.result.insert("1.0", text or "")
        self.btn_copy.config(state="normal")
        self.status.config(text="Nur ein Vorschlag — wird nicht gespeichert.", fg="#404040")

    def _copy(self) -> None:
        self.win.clipboard_clear()
        self.win.clipboard_append(self.result.get("1.0", "end").strip())
        self.status.config(text="Kopiert.", fg="#404040")
