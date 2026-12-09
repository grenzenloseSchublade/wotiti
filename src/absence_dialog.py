"""Abwesenheiten (Urlaub / Krank / Frei): Eintragen-Dialog und Kontextmenü.

Ein Arbeitstag mit 0 h gilt als »vergessen«, nicht als Urlaub — Urlaub,
Krankheit und Gleittage werden deshalb ausdrücklich hier eingetragen.
Gespeichert wird je Tag in der Tabelle ``absences`` (siehe
:func:`db_helper.replace_absences`); die Soll-Wirkung regelt
:func:`utils.effective_day_target`.

Ein Zeitraum schreibt nur Arbeitstage (Soll > 0, kein Feiertag) — Wochenenden
und Feiertage werden still übersprungen. Vorhandene Einträge werden
überschrieben; Eintragen und Entfernen lassen sich per Strg+Z zurücknehmen.
"""

from __future__ import annotations

from datetime import date, timedelta
from tkinter import BooleanVar, Button, Checkbutton, Entry, Frame, Label, Menu, StringVar, Toplevel, messagebox
from tkinter.ttk import Combobox

from db_helper import get_absences_for_range, replace_absences
from utils import ABSENCE_LABELS, absence_label, fmt_days, parse_ui_date, target_hours_for

_BG = "#C0C0C0"
_LBL = {"bg": _BG, "fg": "black", "font": ("MS Sans Serif", 10)}
_ENTRY = {"font": ("MS Sans Serif", 10), "bg": "#FFFFFF", "fg": "black", "relief": "sunken", "borderwidth": 2}
_BTN = {"bg": "#D4D0C8", "fg": "black", "font": ("MS Sans Serif", 10), "relief": "raised", "borderwidth": 2}
# Auswahl im Dialog: (kind, Anzeige)
KIND_CHOICES = (("urlaub", "Urlaub"), ("krank", "Krank"), ("frei", "Frei (Gleitzeit)"))
MAX_RANGE_DAYS = 366


def workdays_between(start: date, end: date, cfg: dict) -> list[date]:
    """Arbeitstage (Soll > 0, kein Feiertag) in ``start..end`` (inkl.)."""
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    return [d for d in days if target_hours_for(d, cfg) > 0]


def _fmt(d: date) -> str:
    return d.strftime("%d.%m.%Y")


# ---------------------------------------------------------------------------
# Kontextmenü (Monat, Woche) + Entfernen
# ---------------------------------------------------------------------------


def build_absence_menu(app, widget, day: date, absence) -> Menu:
    """Kontextmenü »Abwesenheit eintragen... / entfernen« für ``day``."""
    menu = Menu(widget, tearoff=0)
    # Tk räumt Menü-Widgets nicht selbst ab (siehe day_list).
    menu.bind("<Unmap>", lambda _e: menu.after_idle(menu.destroy))
    menu.add_command(label="Abwesenheit eintragen...", command=lambda: app.open_absence_dialog(day))
    menu.add_command(
        label=f"Abwesenheit entfernen ({absence_label(absence)})" if absence else "Abwesenheit entfernen",
        state="normal" if absence else "disabled",
        command=lambda: remove_absences(app, day, day),
    )
    return menu


def show_absence_menu(app, widget, event, day: date, absence) -> None:
    menu = build_absence_menu(app, widget, day, absence)
    try:
        menu.tk_popup(event.x_root, event.y_root)
    finally:
        # Ohne grab_release bleibt unter X11 ein Pointer-Grab hängen.
        menu.grab_release()


def remove_absences(app, start: date, end: date) -> int:
    """Entfernt alle Abwesenheiten in ``start..end`` (mit Rückgängig)."""
    name = app._get_name_silent()
    conn = app.db_conn
    if not conn or not name:
        return 0
    old = get_absences_for_range(conn, name, start, end, with_note=True)
    if not old:
        app._flash_status("Keine Abwesenheit im Zeitraum.", ms=5000)
        return 0
    if not replace_absences(conn, name, list(old), {}):
        app.write("Abwesenheit konnte nicht entfernt werden.", error=True)
        return 0
    app._after_absence_change()
    total = sum(float(v[1]) for v in old.values())
    where = _fmt(start) if start == end else f"{_fmt(start)}–{_fmt(end)}"
    app._flash_status(
        f"Abwesenheit entfernt: {fmt_days(total)} ({where})",
        undo=lambda: replace_absences(conn, name, list(old), old),
    )
    return len(old)


# ---------------------------------------------------------------------------
# Dialog
# ---------------------------------------------------------------------------


class AbsenceDialog:
    """Modaler Dialog »Abwesenheit eintragen« (Win95-Stil wie »Zeit nachtragen«)."""

    def __init__(self, app, day: date):
        self.app = app
        name = app._get_name_silent()
        self.existing = get_absences_for_range(app.db_conn, name, day, day, with_note=True).get(day.isoformat())

        win = Toplevel(app.master)
        self.win = win
        win.title("Abwesenheit eintragen")
        win.configure(bg=_BG)
        win.withdraw()
        win.transient(app.master)

        Label(win, text="Art:", **_LBL).grid(row=0, column=0, padx=8, pady=4, sticky="w")
        self.kind_combo = Combobox(
            win, font=("MS Sans Serif", 10), width=18, state="readonly", values=[t for _k, t in KIND_CHOICES]
        )
        kind = self.existing[0] if self.existing else "urlaub"
        self.kind_combo.set(dict(KIND_CHOICES)[kind])
        self.kind_combo.grid(row=0, column=1, padx=8, pady=4, sticky="w")

        self.from_var = StringVar(value=_fmt(day))
        self.to_var = StringVar(value=_fmt(day))
        Label(win, text="Von:", **_LBL).grid(row=1, column=0, padx=8, pady=4, sticky="w")
        self.from_entry = Entry(win, textvariable=self.from_var, width=12, **_ENTRY)
        self.from_entry.grid(row=1, column=1, padx=8, pady=4, sticky="w")
        Label(win, text="Bis:", **_LBL).grid(row=2, column=0, padx=8, pady=4, sticky="w")
        self.to_entry = Entry(win, textvariable=self.to_var, width=12, **_ENTRY)
        self.to_entry.grid(row=2, column=1, padx=8, pady=4, sticky="w")

        self.half_var = BooleanVar(value=bool(self.existing and float(self.existing[1]) < 1.0))
        self.half_check = Checkbutton(
            win,
            text="halber Tag",
            variable=self.half_var,
            bg=_BG,
            activebackground=_BG,
            font=("MS Sans Serif", 10),
        )
        self.half_check.grid(row=3, column=1, padx=4, pady=2, sticky="w")

        Label(win, text="Notiz:", **_LBL).grid(row=4, column=0, padx=8, pady=4, sticky="w")
        self.note_var = StringVar(value=self.existing[2] if self.existing else "")
        Entry(win, textvariable=self.note_var, width=28, **_ENTRY).grid(row=4, column=1, padx=8, pady=4, sticky="ew")

        Label(
            win,
            text="Wochenenden und Feiertage werden übersprungen.",
            bg=_BG,
            fg="#404040",
            font=("MS Sans Serif", 8),
        ).grid(row=5, column=0, columnspan=2, padx=8, pady=(2, 0), sticky="w")

        btns = Frame(win, bg=_BG)
        btns.grid(row=6, column=0, columnspan=2, pady=12)
        Button(btns, text="Speichern", command=self.save, **_BTN).pack(side="left", padx=5)
        if self.existing:
            Button(btns, text="Entfernen", command=self.remove, **_BTN).pack(side="left", padx=5)
        Button(btns, text="Abbrechen", command=win.destroy, **_BTN).pack(side="left", padx=5)
        win.grid_columnconfigure(1, weight=1)

        # »halber Tag« nur bei einem einzelnen Tag; »Bis« folgt einem späteren »Von«.
        self.from_var.trace_add("write", lambda *_a: self._sync())
        self.to_var.trace_add("write", lambda *_a: self._sync())
        self.from_entry.bind("<FocusOut>", lambda _e: self._follow_from())
        self._sync()

        win.bind("<Escape>", lambda _e: win.destroy())
        win.bind("<Return>", lambda e: app._on_dialog_return(e, self.save))
        app._fit_and_center(win, min_w=320)
        self.from_entry.focus_set()

    # ------------------------------------------------------------------
    def _range(self) -> tuple[date | None, date | None]:
        return parse_ui_date(self.from_var.get()), parse_ui_date(self.to_var.get())

    def _sync(self) -> None:
        start, end = self._range()
        single = start is not None and start == end
        if not single:
            self.half_var.set(False)
        self.half_check.config(state="normal" if single else "disabled")

    def _follow_from(self) -> None:
        start, end = self._range()
        if start is not None and (end is None or end < start):
            self.to_var.set(_fmt(start))

    def _kind(self) -> str:
        shown = self.kind_combo.get()
        return next((k for k, t in KIND_CHOICES if t == shown), "urlaub")

    def _warn(self, text: str) -> bool:
        messagebox.showwarning("Abwesenheit", text, parent=self.win)
        return False

    def save(self) -> bool:
        """Trägt die Abwesenheit für alle Arbeitstage im Zeitraum ein."""
        app = self.app
        start, end = self._range()
        if start is None or end is None:
            return self._warn("Bitte gültige Daten eingeben (TT.MM.JJJJ).")
        if end < start:
            return self._warn("»Bis« liegt vor »Von«.")
        if (end - start).days >= MAX_RANGE_DAYS:
            return self._warn("Zeitraum zu lang (höchstens ein Jahr).")
        name = app._get_name_silent()
        conn = app.db_conn
        if not conn or not name:
            return self._warn("Bitte zuerst einen Benutzer wählen.")
        days = workdays_between(start, end, app.config)
        if not days:
            return self._warn("Im Zeitraum liegt kein Arbeitstag (Wochenende/Feiertag).")
        kind = self._kind()
        fraction = 0.5 if (self.half_var.get() and start == end) else 1.0
        note = self.note_var.get().strip()
        isos = [d.isoformat() for d in days]
        old_all = get_absences_for_range(conn, name, start, end, with_note=True)
        old = {iso: v for iso, v in old_all.items() if iso in isos}
        if not replace_absences(conn, name, isos, {iso: (kind, fraction, note) for iso in isos}):
            return self._warn("Abwesenheit konnte nicht gespeichert werden.")
        self.win.destroy()
        app._after_absence_change()
        amount = fmt_days(fraction * len(days))
        app._flash_status(
            f"{ABSENCE_LABELS[kind]} eingetragen: {amount}",
            undo=lambda: replace_absences(conn, name, isos, old),
        )
        return True

    def remove(self) -> bool:
        """Entfernt alle Abwesenheiten im Zeitraum Von..Bis."""
        start, end = self._range()
        if start is None or end is None or end < start:
            return self._warn("Bitte einen gültigen Zeitraum eingeben.")
        self.win.destroy()
        return remove_absences(self.app, start, end) > 0
