"""Übertragen-Ansicht und KI-Buchungstext-Dialog.

Übertragen: Ein Tag, eine Zeile je Projekt — genau so, wie die Zeiten ins
Firmensystem getippt werden (Projekt · Zeit · Buchungstext). Gerundet wird
nur hier und nur die Projekt-Tagessumme (Einstellung »Rundung«); die
Rohdaten bleiben minutengenau. Pro Zeile »Kopieren« (Tab-getrennt, passt in
Tabellen und Webformulare) und ein »übertragen«-Haken, der sofort speichert.

KI: Optionaler Dialog, der die Stichpunkte einer Notiz zu einem Buchungstext
ausformuliert. Zeigt vor dem Senden den exakten Text, der übermittelt wird.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from tkinter import BooleanVar, Button, Checkbutton, Frame, Label, Text, Toplevel, messagebox

import ai_assist
from db_helper import (
    compute_last_n_days_hours_by_project,
    get_daily_meta_for_range,
    set_daily_transferred,
)
from ui_widgets import _ToolTip, resolve_project_color
from utils import fmt_transfer_duration, round_transfer_minutes

logger = logging.getLogger(__name__)

_WD = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
_BG = "#C0C0C0"
_LBL = {"bg": _BG, "fg": "black", "font": ("MS Sans Serif", 10)}
_BTN = {"bg": "#D4D0C8", "fg": "black", "font": ("MS Sans Serif", 9), "relief": "raised", "borderwidth": 2}


def transfer_rows(app, day: date) -> list[dict]:
    """Zeilen der Übertragen-Ansicht für ``day`` (ein Eintrag je Projekt).

    Rückgabe: ``[{project, raw_min, min, time, note, transferred}]``, sortiert
    nach Projektname. ``min`` ist gerundet laut Config, ``time`` formatiert.
    """
    name = app._get_name_silent()
    if not app.db_conn or not name:
        return []
    cfg = app.config
    step = int(cfg.get("transfer_round_minutes", 0) or 0)
    mode = cfg.get("transfer_round_mode", "nearest")
    fmt = cfg.get("transfer_time_format", "hm")
    iso = day.strftime("%Y-%m-%d")
    by_day = compute_last_n_days_hours_by_project(app.db_conn, name, n=1, end_date=day)
    hours = by_day[0][1] if by_day else {}
    meta = get_daily_meta_for_range(app.db_conn, name, [iso])
    rows = []
    for proj in sorted(hours):
        raw_min = round(hours[proj] * 60)
        if raw_min <= 0:
            continue
        mins = round_transfer_minutes(raw_min, step, mode)
        m = meta.get((proj, iso), {})
        rows.append(
            {
                "project": proj,
                "raw_min": raw_min,
                "min": mins,
                "time": fmt_transfer_duration(mins, fmt),
                "note": m.get("note", "") or "",
                "transferred": bool(m.get("transferred")),
            }
        )
    return rows


def row_clip_text(row: dict) -> str:
    """Tab-getrennte Zeile fürs Firmensystem (Notiz-Umbrüche → ``; ``)."""
    note = "; ".join(line for line in row["note"].splitlines() if line.strip())
    return f"{row['project']}\t{row['time']}\t{note}"


class TransferDialog:
    """Nicht-modales Fenster »Übertragen« für einen Tag (mit Tag-Navigation)."""

    def __init__(self, app, day: date | None = None):
        self.app = app
        self.day = day or datetime.now().date()
        win = Toplevel(app.master)
        self.win = win
        win.title("Übertragen ins Firmensystem")
        win.configure(bg=_BG)
        win.withdraw()
        win.transient(app.master)
        win.bind("<Escape>", lambda _e: win.destroy())
        win.bind("<Control-c>", lambda _e: self._copy_all())

        nav = Frame(win, bg=_BG)
        nav.pack(fill="x", padx=8, pady=(8, 4))
        Button(nav, text="‹", width=3, command=lambda: self._step(-1), **_BTN).pack(side="left")
        self._title = Label(nav, text="", bg=_BG, fg="#000080", font=("MS Sans Serif", 10, "bold"), width=24)
        self._title.pack(side="left", padx=6)
        Button(nav, text="›", width=3, command=lambda: self._step(1), **_BTN).pack(side="left")
        Button(nav, text="Heute", command=self._today, **_BTN).pack(side="left", padx=(6, 0))

        self._table = Frame(win, bg=_BG, relief="sunken", borderwidth=2, padx=6, pady=4)
        self._table.pack(fill="both", expand=True, padx=8, pady=4)

        foot = Frame(win, bg=_BG)
        foot.pack(fill="x", padx=8, pady=(2, 8))
        self._sum = Label(foot, text="", bg=_BG, fg="black", font=("MS Sans Serif", 10, "bold"))
        self._sum.pack(side="left")
        Button(foot, text="Schließen", command=win.destroy, **_BTN).pack(side="right")
        self._btn_all = Button(foot, text="Alle übertragen", command=self._mark_all, **_BTN)
        self._btn_all.pack(side="right", padx=(0, 6))
        btn_copy = Button(foot, text="Tag kopieren", command=self._copy_all, **_BTN)
        btn_copy.pack(side="right", padx=(0, 6))
        _ToolTip(btn_copy, "Alle Zeilen Tab-getrennt in die Zwischenablage (Strg+C)")
        self._status = Label(win, text="", bg=_BG, fg="#404040", font=("MS Sans Serif", 8), anchor="w")
        self._status.pack(fill="x", padx=8, pady=(0, 6))

        self._rows: list[dict] = []
        self.render()
        win.update_idletasks()
        w, h = max(560, win.winfo_reqwidth()), win.winfo_reqheight()
        x = app.master.winfo_x() + (app.master.winfo_width() - w) // 2
        y = max(0, app.master.winfo_y() + 60)
        win.geometry(f"+{x}+{y}")
        win.minsize(w, h)
        win.deiconify()

    # ------------------------------------------------------------------
    def _step(self, delta: int) -> None:
        new = self.day + timedelta(days=delta)
        if new > datetime.now().date():
            return
        self.day = new
        self.render()

    def _today(self) -> None:
        self.day = datetime.now().date()
        self.render()

    def render(self) -> None:
        app = self.app
        for child in self._table.winfo_children():
            child.destroy()
        self._title.config(text=f"{_WD[self.day.weekday()]} {self.day.strftime('%d.%m.%Y')}")
        self._rows = transfer_rows(app, self.day)
        hdr = {"bg": _BG, "fg": "#404040", "font": ("MS Sans Serif", 8, "bold")}
        for col, text in enumerate(("Projekt", "Zeit", "Buchungstext", "", "übertragen")):
            Label(self._table, text=text, anchor="w", **hdr).grid(row=0, column=col, sticky="w", padx=3)
        if not self._rows:
            Label(self._table, text="Keine abgeschlossenen Zeiten an diesem Tag.", **_LBL).grid(
                row=1, column=0, columnspan=5, sticky="w", pady=6
            )
        ai_on = bool(app.config.get("ai_enabled"))
        for i, row in enumerate(self._rows, start=1):
            color = resolve_project_color(app.config, row["project"])
            Label(self._table, text=f"█ {row['project']}", bg=_BG, fg=color, font=("MS Sans Serif", 10, "bold")).grid(
                row=i, column=0, sticky="nw", padx=3, pady=2
            )
            t = Label(self._table, text=row["time"], **_LBL)
            t.grid(row=i, column=1, sticky="nw", padx=3, pady=2)
            if row["min"] != row["raw_min"]:
                _ToolTip(t, f"gerundet aus {fmt_transfer_duration(row['raw_min'], 'hm')}")
            note = row["note"] or "(keine Notiz)"
            Label(
                self._table,
                text=note,
                bg=_BG,
                fg="black" if row["note"] else "#808080",
                font=("MS Sans Serif", 9),
                wraplength=280,
                justify="left",
                anchor="w",
            ).grid(row=i, column=2, sticky="nw", padx=3, pady=2)
            btns = Frame(self._table, bg=_BG)
            btns.grid(row=i, column=3, sticky="nw", padx=3, pady=1)
            Button(btns, text="Kopieren", command=lambda r=row: self._copy_row(r), **_BTN).pack(side="left")
            if ai_on:
                b = Button(btns, text="KI...", command=lambda r=row: self._ai(r), **_BTN)
                b.pack(side="left", padx=(3, 0))
                _ToolTip(b, "Stichpunkte zu einem Buchungstext ausformulieren")
            var = BooleanVar(value=row["transferred"])
            Checkbutton(
                self._table,
                variable=var,
                command=lambda r=row, v=var: self._set_transferred(r, v.get()),
                bg=_BG,
                activebackground=_BG,
                selectcolor="#FFFFFF",
            ).grid(row=i, column=4, sticky="n", pady=1)
        self._table.grid_columnconfigure(2, weight=1)

        total = sum(r["min"] for r in self._rows)
        fmt = app.config.get("transfer_time_format", "hm")
        self._sum.config(text=f"Σ {fmt_transfer_duration(total, fmt)}" if self._rows else "")
        open_rows = [r for r in self._rows if not r["transferred"]]
        self._btn_all.config(state="normal" if open_rows else "disabled")
        live = self.day == datetime.now().date() and app.timer_running
        step = int(app.config.get("transfer_round_minutes", 0) or 0)
        hints = []
        if step:
            mode = "aufgerundet" if app.config.get("transfer_round_mode") == "up" else "gerundet"
            hints.append(f"Zeiten auf {step} min {mode} (Einstellungen › Übertragen).")
        if live:
            hints.append("Laufende Sitzung ist noch nicht enthalten.")
        self._status.config(text="  ".join(hints))

    # ------------------------------------------------------------------
    def _clip(self, text: str) -> None:
        self.win.clipboard_clear()
        self.win.clipboard_append(text)

    def _copy_row(self, row: dict) -> None:
        self._clip(row_clip_text(row))
        msg = f"»{row['project']}« kopiert — im Firmensystem einfügen"
        self._status.config(text=msg + ("." if row["transferred"] else ", dann Haken »übertragen« setzen."))

    def _copy_all(self) -> None:
        if not self._rows:
            return
        self._clip("\n".join(row_clip_text(r) for r in self._rows))
        self._status.config(text=f"{len(self._rows)} Zeilen kopiert (Tab-getrennt).")

    def _set_transferred(self, row: dict, value: bool) -> None:
        app = self.app
        name = app._get_name_silent()
        if not name:
            return
        iso = self.day.strftime("%Y-%m-%d")
        today_iso = datetime.now().date().strftime("%Y-%m-%d")
        set_daily_transferred(
            app.db_conn, name, row["project"], iso, value, transferred_at=(today_iso if value else None)
        )
        app._after_transfer_change()
        self.render()

    def _mark_all(self) -> None:
        for row in [r for r in self._rows if not r["transferred"]]:
            self._set_transferred(row, True)

    def _ai(self, row: dict) -> None:
        # Tag + DB-Verbindung JETZT festhalten: der KI-Dialog ist nicht modal —
        # blättert der Nutzer weiter oder wechselt die DB, darf der Text nicht
        # auf einem anderen Tag / in einer anderen Datenbank landen.
        day = self.day
        conn = self.app.db_conn

        def _apply(text: str) -> None:
            self.app._apply_ai_note(row["project"], day, text, conn=conn)
            if self.win.winfo_exists():
                self.render()

        AiTextDialog(self.app, row["project"], row["note"], fmt_transfer_duration(row["min"], "hm"), _apply, self.win)


class AiTextDialog:
    """Buchungstext per KI: Vorschau des gesendeten Texts → Ergebnis → übernehmen."""

    def __init__(self, app, project: str, keywords: str, duration: str, on_apply, parent=None):
        self.app = app
        self.on_apply = on_apply
        parent = parent or app.master
        if not app.config.get("ai_enabled"):
            messagebox.showinfo("KI", "Der KI-Assistent ist ausgeschaltet (Einstellungen › KI).", parent=parent)
            return
        win = Toplevel(parent)
        self.win = win
        win.title("Buchungstext formulieren")
        win.configure(bg=_BG)
        win.withdraw()
        win.transient(parent)
        win.bind("<Escape>", lambda _e: win.destroy())
        cfg = app.config
        endpoint = ai_assist.endpoint_for(cfg)

        Label(win, text="Stichpunkte (bearbeitbar):", **_LBL).pack(anchor="w", padx=8, pady=(8, 0))
        self.kw = Text(win, height=3, width=52, wrap="word", font=("MS Sans Serif", 10), bg="#FFFFFF", fg="black")
        self.kw.pack(fill="x", padx=8)
        self.kw.insert("1.0", keywords)
        self.project = project
        self.duration = duration
        self.send_dur = BooleanVar(value=False)
        Checkbutton(
            win,
            text=f"Dauer mitsenden ({duration})",
            variable=self.send_dur,
            command=self._update_preview,
            bg=_BG,
            activebackground=_BG,
            selectcolor="#FFFFFF",
            font=("MS Sans Serif", 9),
        ).pack(anchor="w", padx=8)
        self.kw.bind("<KeyRelease>", lambda _e: self._update_preview())

        Label(
            win,
            text=f"Wird gesendet an {endpoint or '(keine Adresse)'}:",
            bg=_BG,
            fg="#404040",
            font=("MS Sans Serif", 8),
        ).pack(anchor="w", padx=8, pady=(6, 0))
        self.preview = Text(win, height=5, width=52, wrap="word", font=("Courier New", 8), bg="#E8E8E8", fg="#404040")
        self.preview.pack(fill="x", padx=8)
        self._update_preview()

        Label(win, text="Vorschlag (bearbeitbar):", **_LBL).pack(anchor="w", padx=8, pady=(6, 0))
        self.result = Text(win, height=4, width=52, wrap="word", font=("MS Sans Serif", 10), bg="#FFFFFF", fg="black")
        self.result.pack(fill="x", padx=8)

        bar = Frame(win, bg=_BG)
        bar.pack(fill="x", padx=8, pady=8)
        self.btn_send = Button(bar, text="Senden", command=self._send, **_BTN)
        self.btn_send.pack(side="left")
        self.btn_apply = Button(bar, text="Als Notiz übernehmen", command=self._apply, state="disabled", **_BTN)
        self.btn_apply.pack(side="left", padx=(6, 0))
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
        x = parent.winfo_rootx() + 40
        y = parent.winfo_rooty() + 40
        win.geometry(f"+{x}+{y}")
        win.deiconify()
        self.kw.focus_set()

    def _user_text(self) -> str:
        return ai_assist.build_user_prompt(
            self.kw.get("1.0", "end").strip(), self.project, self.duration if self.send_dur.get() else ""
        )

    def _update_preview(self) -> None:
        self.preview.config(state="normal")
        self.preview.delete("1.0", "end")
        self.preview.insert("1.0", self._user_text())
        self.preview.config(state="disabled")

    def _send(self) -> None:
        if not self.kw.get("1.0", "end").strip():
            self.status.config(text="Bitte zuerst Stichpunkte eingeben.", fg="#B00020")
            return
        self.btn_send.config(state="disabled", text="Sende...")
        self.status.config(text="Warte auf Antwort...", fg="#404040")
        ai_assist.complete_async(self.app.master, dict(self.app.config), self._user_text(), self._done)

    def _done(self, text: str | None, err: str | None) -> None:
        if not self.win.winfo_exists():
            return
        self.btn_send.config(state="normal", text="Neu")
        if err:
            self.status.config(text=err, fg="#B00020")
            return
        self.result.delete("1.0", "end")
        self.result.insert("1.0", text or "")
        self.btn_apply.config(state="normal")
        self.btn_copy.config(state="normal")
        self.status.config(text="Vorschlag prüfen und ggf. anpassen.", fg="#404040")

    def _text(self) -> str:
        return self.result.get("1.0", "end").strip()

    def _copy(self) -> None:
        self.win.clipboard_clear()
        self.win.clipboard_append(self._text())
        self.status.config(text="Kopiert.", fg="#404040")

    def _apply(self) -> None:
        text = self._text()
        if text:
            self.on_apply(text)
        self.win.destroy()
