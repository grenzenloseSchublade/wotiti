"""Einstellungs-Dialog: Datenbank, Benutzer/Projekt, Auswertung, Pomodoro & Co.

Aus ``app.py`` extrahiert; hält eine Back-Referenz auf die App für Config,
DB-Verbindung, Widgets und die geteilten Helfer (``_activate_database``,
``_save_config_safe``, ``_refresh_comboboxes``, …), die auch außerhalb des
Dialogs gebraucht werden und deshalb auf der App bleiben. Der komplette
Aufbau passiert im Konstruktor; der Dialog ist modal (``grab_set``) und
schreibt erst bei »Speichern« in die Config.
"""

import contextlib
import glob
import logging
import os
import subprocess
import sys
import threading
from shutil import which
from tkinter import (
    END,
    BooleanVar,
    Button,
    Checkbutton,
    Entry,
    Frame,
    Label,
    LabelFrame,
    Listbox,
    Radiobutton,
    Spinbox,
    StringVar,
    Toplevel,
    messagebox,
)
from tkinter.ttk import Combobox

if sys.platform.startswith("win"):
    import winsound
else:
    winsound = None

import ai_assist
from db_helper import (
    create_break_events_table,
    create_connection,
    create_events_table,
    create_main_table,
    get_all_projects,
    get_all_users,
    get_archivable_overview,
    set_archived,
)
from ui_widgets import _ToolTip
from utils import (
    DE_SUBDIVISIONS,
    PATH_TO_DATA,
    PATH_TO_SOUNDS,
    POMODORO_INT_RANGES,
    TRANSFER_ROUND_STEPS,
    _coerce_target_hours,
    _try_import_holidays,
    autostart_supported,
    get_autostart,
    open_path,
    parse_duration_minutes,
    parse_time_range,
    parse_ui_date,
    set_autostart,
)

# Anzeige-Label für »Standard-Projekt leer« = zuletzt genutztes Projekt.
LAST_PROJECT_LABEL = "(zuletzt genutztes)"
_TABS = ("Erfassung", "Anzeige", "Pomodoro", "Übertragen & KI", "Daten")
_WD = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")


def _fmt_target(hours: float) -> str:
    total = round(hours * 60)
    return f"{total // 60}:{total % 60:02d}" if total % 60 else str(total // 60)


def _fmt_balance(hours: float) -> str:
    """Anfangssaldo fürs Eingabefeld: ``-2:30`` / ``7:30`` / ``0``."""
    sign = "-" if hours < 0 else ""
    return sign + _fmt_target(abs(hours))


def _parse_target(text: str) -> float | None:
    """Sollzeit-Feld: ``8``, ``7,5``, ``7:30``, ``0`` → Stunden; sonst None."""
    raw = (text or "").strip().replace(",", ".")
    if not raw:
        return 0.0
    try:
        if ":" in raw:
            h, m = raw.split(":", 1)
            val = int(h) + int(m) / 60
        else:
            val = float(raw)
    except ValueError:
        mins = parse_duration_minutes(raw)
        return None if mins is None else mins / 60
    return val if 0 <= val <= 24 else None


def _parse_balance_hours(text: str) -> float | None:
    """Anfangssaldo: wie die Sollzeit (``7:30``, ``2,5``), aber mit Vorzeichen
    (``-2,5``, ``+12``) und ohne 24-h-Grenze; leer = 0. Ungültig → None."""
    raw = (text or "").strip().replace(" ", "")
    sign = -1.0 if raw.startswith("-") else 1.0
    raw = raw.lstrip("+-")
    if not raw:
        return 0.0
    try:
        if ":" in raw:
            h, m = raw.split(":", 1)
            if not (m.isdigit() and int(m) < 60):
                return None
            val = int(h) + int(m) / 60
        else:
            val = float(raw.replace(",", "."))
    except ValueError:
        return None
    return sign * val if 0 <= val <= 10000 else None


logger = logging.getLogger(__name__)


class SettingsDialog:
    """Baut und zeigt das Einstellungsfenster (modal, zentriert über der App)."""

    def __init__(self, app):
        self.app = app
        # Phase 2.1: Settings sind jederzeit öffenbar; nur DB-Sektion wird
        # bei laufender Session ausgegraut, weil ein DB-Wechsel mitten in
        # einer Session den State korrumpieren würde.
        sessions_active = any(self.app.session_active.values())

        win = Toplevel(self.app.master)
        win.title("Einstellungen")
        win.configure(bg="#C0C0C0")
        # Unsichtbar aufbauen, erst fertig zentriert zeigen (kein Aufblitzen
        # oben links) — siehe App._show_modal.
        win.withdraw()
        win.transient(self.app.master)
        # Geometrie wird am Ende aus dem tatsächlichen Inhalt berechnet
        # (winfo_reqheight), damit das Fenster auf Windows wie Linux trotz
        # unterschiedlicher Font-Metriken genau passt und die unteren Buttons
        # nie abgeschnitten werden.

        lbl = {"bg": "#C0C0C0", "fg": "black", "font": ("MS Sans Serif", 10)}
        btn = {"bg": "#D4D0C8", "fg": "black", "font": ("MS Sans Serif", 10), "relief": "raised", "borderwidth": 2}
        chk = {
            "bg": "#C0C0C0",
            "fg": "black",
            "selectcolor": "#FFFFFF",
            "activebackground": "#C0C0C0",
            "font": ("MS Sans Serif", 10),
        }
        entry = {"font": ("MS Sans Serif", 10), "bg": "#FFFFFF", "fg": "black"}

        # ── Reiter (Win95-Eigenschaftenseiten) ──
        # Klassische Registerkarten aus Toggle-Buttons statt ttk.Notebook
        # (das auf Windows im modernen »vista«-Stil gezeichnet würde). Alle
        # Seiten liegen in derselben Grid-Zelle; der Inhaltsbereich ist damit
        # so groß wie die größte Seite und springt beim Wechseln nicht.
        tab_bar = Frame(win, bg="#C0C0C0")
        tab_bar.pack(side="top", fill="x", padx=10, pady=(10, 0))
        body = Frame(win, bg="#C0C0C0", relief="raised", borderwidth=2)
        pages: dict[str, Frame] = {}
        page_var = StringVar(value=getattr(type(self), "_last_tab", _TABS[0]))

        def _show_page():
            type(self)._last_tab = page_var.get()
            pages[page_var.get()].tkraise()

        for name in _TABS:
            page = Frame(body, bg="#C0C0C0", padx=8, pady=8)
            page.grid(row=0, column=0, sticky="nsew")
            pages[name] = page
            Radiobutton(
                tab_bar,
                text=name,
                value=name,
                variable=page_var,
                indicatoron=False,
                command=_show_page,
                bg="#C0C0C0",
                selectcolor="#D4D0C8",
                activebackground="#D4D0C8",
                fg="black",
                font=("MS Sans Serif", 10),
                padx=8,
                pady=2,
                borderwidth=2,
            ).pack(side="left")
        body.grid_columnconfigure(0, weight=1)

        def _section(page_name: str, title: str) -> LabelFrame:
            lf = LabelFrame(
                pages[page_name],
                text=title,
                bg="#C0C0C0",
                fg="black",
                font=("MS Sans Serif", 10, "bold"),
                padx=8,
                pady=6,
            )
            lf.pack(fill="x", pady=(0, 6))
            return lf

        # ── Datenbank (Reiter »Daten«) ──
        db_frame = _section("Daten", "Datenbank")

        Label(db_frame, text="Aktive Datenbank:", **lbl).grid(row=0, column=0, sticky="w", pady=2)
        db_var = Combobox(db_frame, font=("MS Sans Serif", 10), width=35)
        db_var.grid(row=0, column=1, padx=5, pady=2, sticky="ew")

        def _refresh_db_list():
            dbs = sorted(glob.glob(os.path.join(PATH_TO_DATA, "**", "*.db"), recursive=True))
            # Die aktive DB immer anbieten und anzeigen — auch wenn sie (über
            # »Durchsuchen…«) außerhalb des Datenordners liegt. Sonst zeigte
            # die Combobox nach »Laden« einen falschen Pfad (ersten Treffer).
            if self.app._db_path and self.app._db_path not in dbs:
                dbs.insert(0, self.app._db_path)
            db_var["values"] = dbs
            if self.app._db_path in dbs:
                db_var.set(self.app._db_path)
            elif dbs:
                db_var.set(dbs[0])

        _refresh_db_list()

        btn_row = Frame(db_frame, bg="#C0C0C0")
        btn_row.grid(row=1, column=0, columnspan=2, pady=(5, 0), sticky="ew")

        def _browse_db():
            from tkinter import filedialog

            path = filedialog.askopenfilename(
                initialdir=PATH_TO_DATA,
                filetypes=[("SQLite Datenbank", "*.db"), ("Alle Dateien", "*.*")],
                parent=win,
            )
            if path:
                db_var.set(path)

        def _new_db():
            from tkinter import filedialog

            path = filedialog.asksaveasfilename(
                initialdir=PATH_TO_DATA,
                defaultextension=".db",
                filetypes=[("SQLite Datenbank", "*.db")],
                parent=win,
            )
            if path:
                try:
                    conn = create_connection(path)
                    if conn:
                        create_main_table(conn)
                        create_events_table(conn)
                        create_break_events_table(conn)
                        conn.close()
                        _refresh_db_list()
                        db_var.set(path)
                        logger.info("Neue Datenbank erstellt: %s", path)
                        self.app.write(f"Neue Datenbank erstellt: {path}")
                except Exception as e:
                    messagebox.showerror("Fehler", f"Datenbank konnte nicht erstellt werden:\n{e}", parent=win)

        def _delete_db():
            target = db_var.get().strip()
            if not target or not os.path.isfile(target):
                messagebox.showwarning("Keine Auswahl", "Bitte eine vorhandene Datenbank auswählen.", parent=win)
                return
            if os.path.abspath(target) == os.path.abspath(self.app._db_path):
                messagebox.showwarning(
                    "Nicht möglich",
                    "Die aktive Datenbank kann nicht gelöscht werden.\nBitte zuerst eine andere Datenbank auswählen.",
                    parent=win,
                )
                return
            if messagebox.askyesno(
                "Datenbank löschen",
                f"Datenbank wirklich löschen?\n\n{target}\n\nDieser Vorgang kann nicht rückgängig gemacht werden!",
                parent=win,
            ):
                try:
                    os.remove(target)
                    _refresh_db_list()
                    logger.info("Datenbank gelöscht: %s", target)
                    self.app.write(f"Datenbank gelöscht: {target}")
                except OSError as e:
                    messagebox.showerror("Fehler", f"Löschen fehlgeschlagen:\n{e}", parent=win)

        def _after_db_load():
            # »Laden« lässt den Dialog offen (ungespeicherte Felder bleiben
            # stehen) — nur die DB-abhängige Anzeige wird nachgezogen: die
            # DB-Liste (Combobox springt auf die jetzt aktive DB) und die
            # Vorschlagslisten für Standard-Benutzer/-Projekt aus der neuen DB.
            _refresh_db_list()
            if self.app.db_conn:
                default_user_var["values"] = get_all_users(self.app.db_conn)
                default_proj_var["values"] = _project_choices()

        Button(
            btn_row,
            text="Laden",
            command=lambda: self.app._activate_database(db_var.get(), win, on_success=_after_db_load),
            **{k: v for k, v in btn.items() if k != "fg"},
            fg="#006400",
        ).pack(side="left", padx=(0, 5))
        Button(btn_row, text="Durchsuchen...", command=_browse_db, **btn).pack(side="left", padx=(0, 5))
        Button(btn_row, text="Neue DB", command=_new_db, **btn).pack(side="left", padx=(0, 5))
        Button(
            btn_row, text="DB löschen", command=_delete_db, fg="#B00020", **{k: v for k, v in btn.items() if k != "fg"}
        ).pack(side="left")

        # Dezenter Hinweis: diese Buttons wirken sofort, nicht erst beim
        # »Speichern« des Dialogs (Bestands-Stil: klein/grau).
        Label(
            db_frame,
            text="Laden, Neue DB und DB löschen wirken sofort — unabhängig von »Speichern«.",
            bg="#C0C0C0",
            fg="#666666",
            font=("MS Sans Serif", 8),
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(3, 0))

        db_frame.grid_columnconfigure(1, weight=1)

        # Phase 2.1: DB-Sektion sperren, solange eine Session läuft.
        if sessions_active:
            db_var.config(state="disabled")
            for child in btn_row.winfo_children():
                with contextlib.suppress(Exception):
                    child.config(state="disabled")
            Label(
                db_frame,
                text="Bitte alle laufenden Sessions stoppen, um den DB-Pfad zu ändern.",
                bg="#C0C0C0",
                fg="#B00020",
                font=("MS Sans Serif", 9, "italic"),
                wraplength=480,
                justify="left",
            ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(6, 0))

        # ════════════════ Reiter »Erfassung« ════════════════
        user_frame = _section("Erfassung", "Benutzer & Projekt")

        Label(user_frame, text="Standard-Benutzer:", **lbl).grid(row=0, column=0, sticky="w", pady=2)
        # readonly: nur bestehende Benutzer/Projekte wählbar (kein Freitext).
        default_user_var = Combobox(user_frame, font=("MS Sans Serif", 10), width=24, state="readonly")
        default_user_var.grid(row=0, column=1, padx=5, pady=2, sticky="w")
        if self.app.db_conn:
            default_user_var["values"] = get_all_users(self.app.db_conn)
        default_user_var.set(self.app.config.get("default_user", ""))

        Label(user_frame, text="Standard-Projekt:", **lbl).grid(row=1, column=0, sticky="w", pady=2)
        default_proj_var = Combobox(user_frame, font=("MS Sans Serif", 10), width=24, state="readonly")
        default_proj_var.grid(row=1, column=1, padx=5, pady=2, sticky="w")

        def _project_choices():
            return [LAST_PROJECT_LABEL, *(get_all_projects(self.app.db_conn) if self.app.db_conn else [])]

        default_proj_var["values"] = _project_choices()
        default_proj_var.set(self.app.config.get("default_project", "") or LAST_PROJECT_LABEL)
        _ToolTip(default_proj_var, "Beim Start vorgewähltes Projekt — »zuletzt genutztes« merkt sich das letzte")

        rec_frame = _section("Erfassung", "Zeiterfassung")
        Label(rec_frame, text="Auto-Stop nach Inaktivität (min):", **lbl).grid(row=0, column=0, sticky="w", pady=2)
        idle_cell = Frame(rec_frame, bg="#C0C0C0")
        idle_cell.grid(row=0, column=1, columnspan=2, padx=5, pady=2, sticky="w")
        idle_timeout_var = Spinbox(idle_cell, from_=0, to=1440, width=6, **entry)
        idle_timeout_var.pack(side="left")
        idle_timeout_var.delete(0, END)
        idle_timeout_var.insert(0, str(self.app.idle_timeout_minutes))
        Label(idle_cell, text="0 = aus", bg="#C0C0C0", fg="#666666", font=("MS Sans Serif", 8)).pack(
            side="left", padx=(6, 0)
        )
        _ToolTip(
            idle_timeout_var,
            "Ohne Maus/Tastatur so lange → Sitzung stoppt automatisch.\n"
            "Der Stopp wird auf den BEGINN der Inaktivität zurückdatiert —\n"
            "die Abwesenheit zählt nicht als Arbeitszeit.",
        )

        Label(rec_frame, text="Sollzeit (h) Mo–So:", **lbl).grid(row=1, column=0, sticky="w", pady=2)
        target_row = Frame(rec_frame, bg="#C0C0C0")
        target_row.grid(row=1, column=1, columnspan=2, sticky="w", padx=5)
        target_vars: list[StringVar] = []
        for i, hours in enumerate(_coerce_target_hours(self.app.config.get("target_hours"))):
            Label(target_row, text=_WD[i], bg="#C0C0C0", fg="#404040", font=("MS Sans Serif", 8)).grid(
                row=0, column=i, padx=1
            )
            var = StringVar(value=_fmt_target(hours))
            Entry(target_row, textvariable=var, width=4, justify="center", **entry).grid(row=1, column=i, padx=1)
            target_vars.append(var)
        _ToolTip(target_row, "Für Soll/Saldo in der Wochenansicht und die Erinnerungen. 7:30 oder 7,5; Feiertage = 0")

        # Gleitzeit-Saldo (Monatsübersicht): Startdatum + Anfangssaldo.
        bal_start_day = parse_ui_date(str(self.app.config.get("balance_start_date", "") or ""))
        balance_start_var = StringVar(value=bal_start_day.strftime("%d.%m.%Y") if bal_start_day else "")
        balance_hours_var = StringVar(value=_fmt_balance(float(self.app.config.get("balance_start_hours", 0.0) or 0.0)))
        Label(rec_frame, text="Gleitzeit ab (TT.MM.JJJJ, leer = aus):", **lbl).grid(row=2, column=0, sticky="w", pady=2)
        bal_start_entry = Entry(rec_frame, textvariable=balance_start_var, width=11, **entry)
        bal_start_entry.grid(row=2, column=1, padx=5, pady=2, sticky="w")
        _ToolTip(
            bal_start_entry,
            "Ab diesem Tag zeigt die Monatsübersicht den laufenden Gleitzeit-Saldo\n"
            "(Anfangssaldo + Ist - Soll je Tag bis heute).",
        )
        Label(rec_frame, text="Anfangssaldo (h):", **lbl).grid(row=3, column=0, sticky="w", pady=2)
        bal_hours_entry = Entry(rec_frame, textvariable=balance_hours_var, width=7, **entry)
        bal_hours_entry.grid(row=3, column=1, padx=5, pady=2, sticky="w")
        _ToolTip(bal_hours_entry, "Saldo am Starttag, z. B. 7:30 oder -2,5")

        remind_frame = _section("Erfassung", "Erinnerungen & Hinweise")
        remind_no_timer_var = BooleanVar(value=bool(self.app.config.get("remind_no_timer", True)))
        remind_window_var = StringVar(value=str(self.app.config.get("remind_window", "08:00-18:00")))
        remind_transfer_var = BooleanVar(value=bool(self.app.config.get("remind_transfer", True)))
        remind_missing_var = BooleanVar(value=bool(self.app.config.get("remind_missing", True)))
        arbzg_var = BooleanVar(value=bool(self.app.config.get("arbzg_hints", True)))
        Checkbutton(
            remind_frame, text="Erinnern, wenn kein Timer läuft, zwischen", variable=remind_no_timer_var, **chk
        ).grid(row=0, column=0, sticky="w")
        Entry(remind_frame, textvariable=remind_window_var, width=12, **entry).grid(row=0, column=1, sticky="w", padx=4)
        Checkbutton(
            remind_frame,
            text="An offene Übertragungen erinnern (Feierabend, Freitag)",
            variable=remind_transfer_var,
            **chk,
        ).grid(row=1, column=0, columnspan=2, sticky="w")
        missing_cb = Checkbutton(
            remind_frame, text="An Arbeitstage ohne Eintrag erinnern", variable=remind_missing_var, **chk
        )
        missing_cb.grid(row=2, column=0, columnspan=2, sticky="w")
        _ToolTip(
            missing_cb,
            "Einmal täglich: vergangene Arbeitstage (diese und letzte Woche) ohne Zeit\n"
            "und ohne Abwesenheit - meist ein vergessener Eintrag.",
        )
        arbzg_cb = Checkbutton(
            remind_frame, text="Arbeitszeitgesetz-Hinweise in der Tagesliste", variable=arbzg_var, **chk
        )
        arbzg_cb.grid(row=3, column=0, columnspan=2, sticky="w")
        _ToolTip(
            arbzg_cb,
            f"Markiert Tage mit mehr als {self.app.config.get('arbzg_max_daily_hours', 10)} h, "
            "zu wenig Pause (30/45 min ab 6/9 h)\n"
            f"oder weniger als {self.app.config.get('arbzg_rest_hours', 11)} h Ruhezeit. Nur Hinweis, keine Prüfung.",
        )
        autostart_var = BooleanVar(value=get_autostart())
        if autostart_supported():
            Checkbutton(remind_frame, text="Mit Windows starten", variable=autostart_var, **chk).grid(
                row=4, column=0, columnspan=2, sticky="w"
            )

        # ════════════════ Reiter »Anzeige« ════════════════
        time_frame = _section("Anzeige", "Hauptfenster")
        # Start/Stop-Liste: Gruppierung nach Projekt (Default) vs. chronologisch.
        entry_chrono_var = BooleanVar(value=bool(self.app.config.get("entry_list_chronological", False)))
        chrono_check = Checkbutton(
            time_frame, text="Einträge chronologisch statt nach Projekt gruppieren", variable=entry_chrono_var, **chk
        )
        chrono_check.grid(row=0, column=0, columnspan=3, sticky="w", pady=2)
        # Bei laufender Session sperren: die Umstellung der Session-Darstellung
        # soll nicht mitten in einer Session erfolgen (sonst wirkt sie verworfen).
        if sessions_active:
            chrono_check.config(state="disabled", disabledforeground="#888888")
            _ToolTip(chrono_check, "Während einer laufenden Sitzung nicht änderbar")

        # Maximale Höhe des Notizfelds: es wächst mit dem Inhalt bis dorthin.
        Label(time_frame, text="Notizfeld max. Zeilen:", **lbl).grid(row=1, column=0, sticky="w", pady=2)
        note_lines_var = Spinbox(time_frame, from_=1, to=6, width=6, **entry)
        note_lines_var.grid(row=1, column=1, padx=5, pady=2, sticky="w")
        note_lines_var.delete(0, END)
        note_lines_var.insert(0, str(int(self.app.config.get("note_field_max_lines", 4))))

        hol_frame = _section("Anzeige", "Arbeitstage & Feiertage")
        Label(hol_frame, text="Land (ISO):", **lbl).grid(row=0, column=0, sticky="w", pady=2)
        holiday_country_var = StringVar(value=str(self.app.config.get("holiday_country", "DE") or "DE"))
        country_entry = Entry(hol_frame, textvariable=holiday_country_var, width=6, **entry)
        country_entry.grid(row=0, column=1, padx=5, pady=2, sticky="w")
        Label(hol_frame, text="Region:", **lbl).grid(row=1, column=0, sticky="w", pady=2)
        subdiv_combo = Combobox(hol_frame, font=("MS Sans Serif", 10), width=28, state="readonly")
        subdiv_combo.grid(row=1, column=1, padx=5, pady=2, sticky="w")
        _NATIONWIDE = "(nur bundesweite Feiertage)"

        def _subdiv_values(country: str) -> list[str]:
            if country == "DE":
                return [_NATIONWIDE, *(f"{code} – {name}" for code, name in DE_SUBDIVISIONS.items())]
            mod = _try_import_holidays()
            codes: list[str] = []
            if mod is not None:
                with contextlib.suppress(Exception):
                    codes = sorted(getattr(mod.country_holidays(country), "subdivisions", ()) or ())
            return [_NATIONWIDE, *codes]

        def _refresh_subdivs(_e=None, keep: str | None = None):
            values = _subdiv_values(holiday_country_var.get().strip().upper() or "DE")
            subdiv_combo["values"] = values
            code = keep if keep is not None else _subdiv_code()
            match = next((v for v in values if v.split(" ", 1)[0] == code), None) if code else None
            subdiv_combo.set(match or _NATIONWIDE)

        def _subdiv_code() -> str:
            val = subdiv_combo.get()
            return "" if not val or val == _NATIONWIDE else val.split(" ", 1)[0]

        _refresh_subdivs(keep=str(self.app.config.get("holiday_subdiv", "") or "").upper())
        country_entry.bind("<FocusOut>", _refresh_subdivs)
        country_entry.bind("<Return>", _refresh_subdivs)

        # Statistik-Optionen: wirken auf die Durchschnitts-/Trend-Auswertungen.
        # »Wochenend-Arbeit zählen« steuert der Schalter im Dashboard selbst.
        exclude_weekends_var = BooleanVar(value=bool(self.app.config.get("exclude_weekends_in_averages", True)))
        include_holidays_var = BooleanVar(value=bool(self.app.config.get("include_holidays_in_exclusion", True)))
        hol_cb = Checkbutton(hol_frame, text="Feiertage ebenfalls ausnehmen", variable=include_holidays_var, **chk)

        def _sync_hol_cb():
            hol_cb.config(state="normal" if exclude_weekends_var.get() else "disabled")

        Checkbutton(
            hol_frame,
            text="Durchschnitte nur über Arbeitstage",
            variable=exclude_weekends_var,
            command=_sync_hol_cb,
            **chk,
        ).grid(row=2, column=0, columnspan=2, sticky="w")
        hol_cb.grid(row=3, column=0, columnspan=2, sticky="w", padx=(20, 0))
        _sync_hol_cb()

        dash_frame = _section("Anzeige", "Auswertung (Dashboard)")
        Label(dash_frame, text="Port:", **lbl).grid(row=0, column=0, sticky="w", pady=2)
        port_var = Spinbox(dash_frame, from_=1024, to=65535, width=8, **entry)
        port_var.grid(row=0, column=1, padx=5, pady=2, sticky="w")
        port_var.delete(0, END)
        port_var.insert(0, str(self.app.config.get("dashboard_port", 8052)))
        Label(dash_frame, text="Farbschema (nach Neustart):", **lbl).grid(row=1, column=0, sticky="w", pady=2)
        theme_var = Combobox(
            dash_frame, font=("MS Sans Serif", 10), width=15, values=["Modern", "Synthwave"], state="readonly"
        )
        theme_var.grid(row=1, column=1, padx=5, pady=2, sticky="w")
        theme_var.set(self.app.config.get("theme", "Modern"))

        # ════════════════ Reiter »Pomodoro« ════════════════
        pomodoro_frame = _section("Pomodoro", "Pomodoro & Pausen")

        pomodoro_enabled_var = BooleanVar(value=self.app.pomodoro_enabled)
        pomodoro_auto_var = BooleanVar(value=self.app.pomodoro_auto_break)
        pomodoro_sound_enabled_var = BooleanVar(value=self.app.pomodoro_sound_enabled)

        # Spinbox-Grenzen aus der Single Source of Truth (POMODORO_INT_RANGES),
        # damit UI, Save-Check und Loader denselben Bereich verwenden.
        _work_lo, _work_hi, _ = POMODORO_INT_RANGES["pomodoro_work_minutes"]
        _break_lo, _break_hi, _ = POMODORO_INT_RANGES["pomodoro_break_minutes"]
        _long_lo, _long_hi, _ = POMODORO_INT_RANGES["pomodoro_long_break_minutes"]
        _every_lo, _every_hi, _ = POMODORO_INT_RANGES["pomodoro_long_break_every"]

        pomo_widgets: list = []

        def _spin(row: int, text: str, lo: int, hi: int, value: int) -> Spinbox:
            pomo_widgets.append(Label(pomodoro_frame, text=text, **lbl))
            pomo_widgets[-1].grid(row=row, column=0, sticky="w", pady=2)
            sb = Spinbox(pomodoro_frame, from_=lo, to=hi, width=6, **entry)
            sb.grid(row=row, column=1, padx=5, pady=2, sticky="w")
            sb.delete(0, END)
            sb.insert(0, str(value))
            pomo_widgets.append(sb)
            return sb

        pomodoro_work_var = _spin(1, "Arbeitszeit (min):", _work_lo, _work_hi, self.app.pomodoro_work_minutes)
        pomodoro_break_var = _spin(2, "Kurze Pause (min):", _break_lo, _break_hi, self.app.pomodoro_break_minutes)
        pomodoro_long_break_var = _spin(
            3, "Lange Pause (min):", _long_lo, _long_hi, self.app.pomodoro_long_break_minutes
        )
        pomodoro_every_var = _spin(
            4, "Lange Pause alle N Pomodoros:", _every_lo, _every_hi, self.app.pomodoro_long_break_every
        )

        # POM-04: Diese Checkbox steuert NICHT den Pausenstart (der erfolgt bei
        # aktivem Pomodoro immer), sondern ob die Session NACH der Pause
        # automatisch fortgesetzt wird (_finish_break).
        _auto_resume_cb = Checkbutton(
            pomodoro_frame, text="Nach Pause automatisch fortsetzen", variable=pomodoro_auto_var, **chk
        )
        _auto_resume_cb.grid(row=5, column=0, columnspan=3, sticky="w", pady=2)
        _ToolTip(_auto_resume_cb, "Session nach Ablauf einer Pomodoro-Pause automatisch weiterlaufen lassen")
        _sound_cb = Checkbutton(pomodoro_frame, text="Sound aktiv", variable=pomodoro_sound_enabled_var, **chk)
        _sound_cb.grid(row=6, column=0, columnspan=3, sticky="w", pady=2)
        pomo_widgets += [_auto_resume_cb, _sound_cb]

        _sound_lbl = Label(pomodoro_frame, text="Sound-Datei:", **lbl)
        _sound_lbl.grid(row=7, column=0, sticky="w", pady=2)
        sound_row = Frame(pomodoro_frame, bg="#C0C0C0")
        sound_row.grid(row=7, column=1, columnspan=2, sticky="w", padx=5)
        sound_file_entry = Entry(sound_row, width=30, **entry)
        sound_file_entry.pack(side="left")
        sound_file_entry.insert(0, self.app.pomodoro_sound_local_path)
        pomo_widgets += [_sound_lbl, sound_file_entry]

        def _browse_sound():
            from tkinter import filedialog

            path = filedialog.askopenfilename(
                initialdir=PATH_TO_SOUNDS,
                filetypes=[("Audio", "*.wav *.opus *.ogg *.mp3 *.m4a"), ("Alle Dateien", "*.*")],
                parent=win,
            )
            if path:
                try:
                    rel = os.path.relpath(path, PATH_TO_DATA).replace("\\", "/")
                except ValueError:
                    rel = path
                sound_file_entry.delete(0, END)
                sound_file_entry.insert(0, rel)

        _browse_btn = Button(
            sound_row,
            text="...",
            command=_browse_sound,
            width=2,
            bg="#D4D0C8",
            fg="black",
            font=("MS Sans Serif", 8),
            relief="raised",
            borderwidth=1,
            pady=0,
        )
        _browse_btn.pack(side="left", padx=(2, 0))

        def _preview_sound():
            """Play first 7 seconds of the selected sound file."""
            path = self.app._resolve_sound_path(sound_file_entry.get().strip())
            if not path or not os.path.isfile(path):
                messagebox.showwarning("Sound", f"Datei nicht gefunden:\n{path}", parent=win)
                return

            def _worker():
                try:
                    is_wav = path.lower().endswith(".wav")
                    if sys.platform.startswith("win"):
                        if is_wav:
                            if winsound is None:
                                raise RuntimeError("winsound module not available")
                            winsound.PlaySound(path, winsound.SND_FILENAME)
                            return
                        exe = which("ffplay") or which("mpv")
                        if exe:
                            cmd = (
                                [exe, "-nodisp", "-autoexit", "-t", "7", path]
                                if "ffplay" in exe
                                else [exe, "--no-video", "--end=7", path]
                            )
                            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                            return
                    elif sys.platform == "darwin" and which("afplay"):
                        subprocess.Popen(
                            ["afplay", "-t", "7", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                        )
                        return
                    else:
                        for cmd_name in ("paplay", "ffplay", "mpv", "play", "aplay"):
                            exe = which(cmd_name)
                            if not exe:
                                continue
                            if cmd_name == "aplay" and not is_wav:
                                continue
                            if cmd_name == "ffplay":
                                subprocess.Popen(
                                    [exe, "-nodisp", "-autoexit", "-t", "7", path],
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL,
                                )
                            elif cmd_name == "mpv":
                                subprocess.Popen(
                                    [exe, "--no-video", "--end=7", path],
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL,
                                )
                            else:
                                subprocess.Popen([exe, path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                            return
                    self.app.master.after(0, self.app.master.bell)
                except Exception as e:
                    logger.warning("Sound preview failed: %s", e)

            threading.Thread(target=_worker, daemon=True).start()

        _play_btn = Button(
            sound_row,
            text="\u25b6",
            command=_preview_sound,
            width=2,
            bg="#D4D0C8",
            fg="black",
            font=("MS Sans Serif", 8),
            relief="raised",
            borderwidth=1,
            pady=0,
        )
        _play_btn.pack(side="left", padx=(2, 0))
        pomo_widgets += [_browse_btn, _play_btn]

        def _sync_pomodoro():
            # Ausgegraut statt versteckt: Werte bleiben sichtbar, aber klar inaktiv.
            state = "normal" if pomodoro_enabled_var.get() else "disabled"
            for w in pomo_widgets:
                with contextlib.suppress(Exception):
                    w.config(state=state)

        Checkbutton(
            pomodoro_frame, text="Pomodoro aktiv", variable=pomodoro_enabled_var, command=_sync_pomodoro, **chk
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=2)
        _sync_pomodoro()

        # ════════════════ Reiter »Übertragen & KI« ════════════════
        tr_frame = _section("Übertragen & KI", "Übertragen ins Firmensystem")
        _round_labels = {0: "keine", **{m: f"auf {m} min" for m in TRANSFER_ROUND_STEPS if m}}
        Label(tr_frame, text="Rundung je Projekt und Tag:", **lbl).grid(row=0, column=0, sticky="w", pady=2)
        round_combo = Combobox(
            tr_frame, font=("MS Sans Serif", 10), width=10, state="readonly", values=list(_round_labels.values())
        )
        round_combo.grid(row=0, column=1, padx=5, pady=2, sticky="w")
        round_combo.set(_round_labels.get(int(self.app.config.get("transfer_round_minutes", 0) or 0), "keine"))
        _mode_labels = {"nearest": "kaufmännisch", "up": "aufrunden"}
        round_mode_combo = Combobox(
            tr_frame, font=("MS Sans Serif", 10), width=12, state="readonly", values=list(_mode_labels.values())
        )
        round_mode_combo.grid(row=0, column=2, padx=5, pady=2, sticky="w")
        round_mode_combo.set(_mode_labels.get(self.app.config.get("transfer_round_mode", "nearest"), "kaufmännisch"))
        Label(tr_frame, text="Zeitformat beim Kopieren:", **lbl).grid(row=1, column=0, sticky="w", pady=2)
        _fmt_labels = {"hm": "1:30 (Std:Min)", "decimal": "1,50 (Dezimal)"}
        fmt_combo = Combobox(
            tr_frame, font=("MS Sans Serif", 10), width=14, state="readonly", values=list(_fmt_labels.values())
        )
        fmt_combo.grid(row=1, column=1, columnspan=2, padx=5, pady=2, sticky="w")
        fmt_combo.set(_fmt_labels.get(self.app.config.get("transfer_time_format", "hm"), "1:30 (Std:Min)"))
        Label(
            tr_frame,
            text="Gerundet wird nur in der Übertragen-Ansicht — gespeichert bleibt minutengenau.",
            bg="#C0C0C0",
            fg="#666666",
            font=("MS Sans Serif", 8),
        ).grid(row=2, column=0, columnspan=3, sticky="w")

        ai_frame = _section("Übertragen & KI", "KI-Assistent (optional)")
        ai_enabled_var = BooleanVar(value=bool(self.app.config.get("ai_enabled", False)))
        _prov_labels = ai_assist.PROVIDER_LABELS
        ai_provider_combo = Combobox(
            ai_frame, font=("MS Sans Serif", 10), width=52, state="readonly", values=list(_prov_labels.values())
        )
        ai_provider_combo.set(_prov_labels[ai_assist.provider_of(self.app.config)])
        # Leere Adresse = Standard des Anbieters; angezeigt wird der Standard,
        # gespeichert wieder "" (siehe _ai_config_from_form).
        ai_url_var = StringVar(
            value=str(self.app.config.get("ai_base_url", "") or "")
            or ai_assist.DEFAULT_URLS[ai_assist.provider_of(self.app.config)]
        )
        ai_model_var = StringVar(value=str(self.app.config.get("ai_model", "") or ""))
        ai_key_var = StringVar(value="")
        # Gespeicherter Schlüssel wird nie angezeigt — nur sein Status.
        key_state = {"stored": str(self.app.config.get("ai_api_key", "") or ""), "clear": False}

        def _provider() -> str:
            return next((k for k, v in _prov_labels.items() if v == ai_provider_combo.get()), "anthropic")

        Checkbutton(
            ai_frame,
            text="Aktiv — Knopf »KI...« in der Übertragen-Ansicht und im Rechtsklickmenü",
            variable=ai_enabled_var,
            **chk,
        ).grid(row=0, column=0, columnspan=3, sticky="w")
        Label(ai_frame, text="Anbieter:", **lbl).grid(row=1, column=0, sticky="w", pady=2)
        ai_provider_combo.grid(row=1, column=1, columnspan=2, padx=5, pady=2, sticky="w")
        Label(ai_frame, text="Modell:", **lbl).grid(row=2, column=0, sticky="w", pady=2)
        # Editierbar: Vorschläge je Anbieter, eigene Modell-IDs erlaubt.
        ai_model_combo = Combobox(ai_frame, textvariable=ai_model_var, font=("MS Sans Serif", 10), width=24)
        ai_model_combo.grid(row=2, column=1, padx=5, pady=2, sticky="w")
        model_tip = _ToolTip(ai_model_combo, "")
        Label(ai_frame, text="Adresse:", **lbl).grid(row=3, column=0, sticky="w", pady=2)
        ai_url_entry = Entry(ai_frame, textvariable=ai_url_var, width=46, **entry)
        ai_url_entry.grid(row=3, column=1, columnspan=2, padx=5, pady=2, sticky="w")
        url_tip = _ToolTip(ai_url_entry, "")
        Label(ai_frame, text="API-Schlüssel:", **lbl).grid(row=4, column=0, sticky="w", pady=2)
        key_row = Frame(ai_frame, bg="#C0C0C0")
        key_row.grid(row=4, column=1, columnspan=2, sticky="w", padx=5)
        Entry(key_row, textvariable=ai_key_var, width=24, show="*", **entry).pack(side="left")
        key_status = Label(ai_frame, text="", bg="#C0C0C0", fg="#666666", font=("MS Sans Serif", 8), justify="left")
        key_status.grid(row=5, column=0, columnspan=3, sticky="w")

        def _key_status_text():
            prov = _provider()
            env_key, src = ai_assist.resolve_api_key({"ai_provider": prov, "ai_api_key": ""})
            if env_key:
                return f"Schlüssel kommt aus {src.removeprefix('Umgebungsvariable ')} (Umgebungsvariable)."
            if ai_key_var.get().strip():
                return "Neuer Schlüssel wird beim Speichern übernommen."
            if key_state["stored"] and not key_state["clear"]:
                if not ai_assist.unprotect_key(key_state["stored"]):
                    return "Gespeicherter Schlüssel ist hier nicht lesbar (anderes Konto/Rechner) — bitte neu eingeben."
                how = "verschlüsselt (Windows-Konto)" if key_state["stored"].startswith("dpapi:") else "unverschlüsselt"
                return f"Schlüssel gespeichert — {how}."
            if prov == "local":
                return "Lokale Modelle (Ollama/LM Studio) brauchen keinen Schlüssel."
            return "Kein Schlüssel hinterlegt — dieser Anbieter braucht einen."

        def _refresh_key_status(*_a):
            key_status.config(text=_key_status_text())

        def _clear_key():
            key_state["clear"] = True
            ai_key_var.set("")
            _refresh_key_status()

        Button(key_row, text="Entfernen", command=_clear_key, **btn).pack(side="left", padx=(4, 0))
        ai_key_var.trace_add("write", _refresh_key_status)

        _url_tips = {
            "anthropic": "Standard: " + ai_assist.ANTHROPIC_URL,
            "openai": "Standard: " + ai_assist.OPENAI_URL,
            "compatible": (
                "Basis-Adresse des Dienstes (OpenAI-Format), z. B.\n"
                "  Mistral:    https://api.mistral.ai/v1\n"
                "  Gemini:     https://generativelanguage.googleapis.com/v1beta/openai\n"
                "  OpenRouter: https://openrouter.ai/api/v1\n"
                "Azure OpenAI wird nicht unterstützt."
            ),
            "local": "Ollama: http://localhost:11434/v1 · LM Studio: http://localhost:1234/v1",
        }
        _model_tips = {
            "compatible": (
                "Modell-ID des Dienstes, z. B. mistral-small-latest,\n"
                "gemini-2.5-flash oder bei OpenRouter anbieter/modell."
            ),
            "local": "Name des installierten Modells (ollama list).",
        }

        def _on_provider(_e=None):
            prov = _provider()
            ai_model_combo.config(values=list(ai_assist.MODEL_SUGGESTIONS[prov]))
            model_tip.set_text(_model_tips.get(prov, "Vorschläge in der Liste — eigene Modell-ID möglich."))
            url_tip.set_text(_url_tips[prov])
            # Modell/Adresse nur tauschen, wenn noch ein Standard (oder nichts) drinsteht.
            known_models = {m for ms in ai_assist.MODEL_SUGGESTIONS.values() for m in ms}
            if ai_model_var.get().strip() in ("", *known_models):
                ai_model_var.set(ai_assist.DEFAULT_MODELS[prov])
            if ai_url_var.get().strip().rstrip("/") in ("", *ai_assist.DEFAULT_URLS.values()):
                ai_url_var.set(ai_assist.DEFAULT_URLS[prov])
            _refresh_key_status()

        ai_provider_combo.bind("<<ComboboxSelected>>", _on_provider)
        # Erstbefüllung ohne Werte-Tausch (gespeichertes Modell bleibt).
        ai_model_combo.config(values=list(ai_assist.MODEL_SUGGESTIONS[_provider()]))
        model_tip.set_text(_model_tips.get(_provider(), "Vorschläge in der Liste — eigene Modell-ID möglich."))
        url_tip.set_text(_url_tips[_provider()])
        _refresh_key_status()
        _ToolTip(
            key_row,
            "Wird nicht im Klartext gespeichert: unter Windows an Ihr Benutzerkonto gebunden\n"
            "verschlüsselt (DPAPI). Alternativ Umgebungsvariable WOTITI_AI_KEY\n"
            "(bzw. ANTHROPIC_API_KEY / OPENAI_API_KEY beim jeweiligen Anbieter).",
        )

        def _test_ai():
            try:
                cfg = _ai_config_from_form()
            except ai_assist.AIError as e:
                key_status.config(text=str(e))
                return
            key_status.config(text="Teste Verbindung...")

            def _done(text, err):
                if key_status.winfo_exists():
                    key_status.config(text=f"Fehler: {err}" if err else f"Verbindung ok — Antwort: {text[:60]}")

            ai_assist.complete_async(self.app.master, cfg, "Projekt: Test\nStichpunkte:\nVerbindungstest", _done)

        Button(ai_frame, text="Verbindung testen", command=_test_ai, **btn).grid(
            row=6, column=0, sticky="w", pady=(4, 0)
        )
        Label(
            ai_frame,
            text="Gesendet werden nur Stichpunkte + Projekt — Vorschau vor jedem Senden.",
            bg="#C0C0C0",
            fg="#666666",
            font=("MS Sans Serif", 8),
        ).grid(row=6, column=1, columnspan=2, sticky="w", padx=5, pady=(4, 0))

        def _ai_config_from_form() -> dict | None:
            prov = _provider()
            new_key = ai_key_var.get().strip()
            stored = "" if key_state["clear"] else key_state["stored"]
            url = ai_url_var.get().strip()
            if url.rstrip("/") == ai_assist.DEFAULT_URLS[prov]:
                url = ""  # Standard nicht festschreiben
            return {
                "ai_enabled": bool(ai_enabled_var.get()),
                "ai_provider": prov,
                "ai_base_url": url,
                "ai_model": ai_model_var.get().strip() or ai_assist.DEFAULT_MODELS[prov],
                "ai_api_key": ai_assist.protect_key(new_key) if new_key else stored,
            }

        # ── Verwaltung (Benutzer/Projekte archivieren) ──
        # Ersetzt das frühere Benutzerverwaltungs-Fenster: Hinzufügen passiert
        # weiterhin schlank über die Comboboxen im Hauptfenster; hier kann man
        # Einträge aus den Auswahl-Listen AUSBLENDEN (archivieren) und wieder
        # einblenden. Daten (Events, Notizen, Statistik) bleiben unangetastet.
        # ── Backup ──
        backup_frame = _section("Daten", "Tägliches Backup")
        Label(backup_frame, text="Ordner:", **lbl).grid(row=0, column=0, sticky="w", pady=2)
        backup_dir_var = StringVar(value=str(self.app.config.get("backup_dir", "") or ""))
        backup_entry = Entry(backup_frame, textvariable=backup_dir_var, width=34, **entry)
        backup_entry.grid(row=0, column=1, padx=5, pady=2, sticky="ew")
        _ToolTip(backup_entry, "Leer = Ordner »backups« neben der Datenbank. Netzlaufwerk/OneDrive möglich.")

        def _browse_backup():
            from tkinter import filedialog

            path = filedialog.askdirectory(initialdir=self.app.backup_dir(), parent=win)
            if path:
                backup_dir_var.set(path)

        def _open_backup():
            path = backup_dir_var.get().strip() or self.app.backup_dir(default_only=True)
            try:
                os.makedirs(path, exist_ok=True)
                open_path(path)
            except OSError as e:
                messagebox.showwarning("Backup-Ordner", f"Ordner konnte nicht geöffnet werden:\n{e}", parent=win)

        Button(backup_frame, text="...", command=_browse_backup, **btn).grid(row=0, column=2, padx=(0, 4))
        Button(backup_frame, text="Öffnen", command=_open_backup, **btn).grid(row=0, column=3)
        Label(backup_frame, text="Aufbewahren (Tage):", **lbl).grid(row=1, column=0, sticky="w", pady=2)
        backup_keep_var = Spinbox(backup_frame, from_=1, to=365, width=6, **entry)
        backup_keep_var.grid(row=1, column=1, padx=5, pady=2, sticky="w")
        backup_keep_var.delete(0, END)
        backup_keep_var.insert(0, str(int(self.app.config.get("backup_keep", 7))))
        backup_frame.grid_columnconfigure(1, weight=1)

        mgmt_frame = _section("Daten", "Verwaltung (aus Auswahllisten ausblenden)")
        show_archived_var = BooleanVar(value=False)
        mgmt_lists: dict[str, Listbox] = {}
        mgmt_rows: dict[str, list[tuple[str, bool, int]]] = {"users": [], "projects": []}

        def _refresh_mgmt():
            overview = get_archivable_overview(self.app.db_conn)
            for kind in ("users", "projects"):
                listbox = mgmt_lists[kind]
                listbox.delete(0, END)
                rows = [r for r in overview[kind] if show_archived_var.get() or not r[1]]
                mgmt_rows[kind] = rows
                for entry_name, entry_archived, n_events in rows:
                    suffix = "  [ausgeblendet]" if entry_archived else ""
                    listbox.insert(END, f"{entry_name}  ({n_events} Einträge){suffix}")

        def _toggle_archived(kind: str):
            listbox = mgmt_lists[kind]
            sel = listbox.curselection()
            if not sel:
                return
            entry_name, entry_archived, _n = mgmt_rows[kind][sel[0]]
            if not entry_archived:
                # Guards: aktive Auswahl, Default-Benutzer bzw. laufende
                # Session nicht ausblenden (Default würde beim nächsten Start
                # sonst still reaktiviert bzw. auf einen anderen ausweichen).
                if kind == "users" and entry_name == self.app.name_entry.get().strip():
                    messagebox.showinfo(
                        "Nicht möglich", "Der aktuell ausgewählte Benutzer kann nicht ausgeblendet werden.", parent=win
                    )
                    return
                if kind == "users" and entry_name == (self.app.config.get("default_user") or "").strip():
                    messagebox.showinfo(
                        "Nicht möglich",
                        "Dieser Benutzer ist als Standard-Benutzer eingetragen — zuerst oben ändern.",
                        parent=win,
                    )
                    return
                if kind == "projects" and entry_name == self.app._get_project_silent():
                    messagebox.showinfo(
                        "Nicht möglich", "Das aktuell ausgewählte Projekt kann nicht ausgeblendet werden.", parent=win
                    )
                    return
                in_session = any(
                    running
                    and ((kind == "users" and s_name == entry_name) or (kind == "projects" and s_proj == entry_name))
                    for (s_name, s_proj), running in self.app.session_active.items()
                )
                if in_session:
                    messagebox.showinfo(
                        "Nicht möglich",
                        "Eintrag hat eine laufende Session und kann nicht ausgeblendet werden.",
                        parent=win,
                    )
                    return
            set_archived(self.app.db_conn, "user" if kind == "users" else "project", entry_name, not entry_archived)
            self.app._combobox_dirty = True
            self.app._refresh_comboboxes(force=True)
            _refresh_mgmt()

        for col, (kind, title) in enumerate((("users", "Benutzer"), ("projects", "Projekte"))):
            Label(mgmt_frame, text=f"{title}:", **lbl).grid(row=0, column=col, sticky="w", padx=(0, 8))
            listbox = Listbox(mgmt_frame, bg="#FFFFFF", fg="black", font=("MS Sans Serif", 9), height=3, width=28)
            listbox.grid(row=1, column=col, sticky="nsew", padx=(0, 8), pady=2)
            mgmt_lists[kind] = listbox
            Button(mgmt_frame, text="Aus-/Einblenden", command=lambda k=kind: _toggle_archived(k), **btn).grid(
                row=2, column=col, sticky="w", padx=(0, 8), pady=(2, 0)
            )
        Checkbutton(
            mgmt_frame,
            text="Ausgeblendete anzeigen",
            variable=show_archived_var,
            command=_refresh_mgmt,
            bg="#C0C0C0",
            fg="black",
            font=("MS Sans Serif", 9),
            activebackground="#C0C0C0",
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(4, 0))
        # Dezenter Hinweis: Archivieren wirkt sofort, nicht erst beim »Speichern«.
        Label(
            mgmt_frame,
            text="Aus-/Einblenden wirkt sofort — unabhängig von »Speichern«.",
            bg="#C0C0C0",
            fg="#666666",
            font=("MS Sans Serif", 8),
        ).grid(row=4, column=0, columnspan=2, sticky="w", pady=(2, 0))
        mgmt_frame.grid_columnconfigure(0, weight=1)
        mgmt_frame.grid_columnconfigure(1, weight=1)
        _refresh_mgmt()

        # ── Entwickler ──
        # Bewusst nur eine Zeile: Pfad + Öffnen (der frühere eingebettete
        # Log-Viewer machte den Dialog fast bildschirmhoch). Für Live-Meldungen
        # gibt es die Konsole im Hauptfenster.
        dev_frame = _section("Daten", "Protokoll")
        log_path = os.path.join(PATH_TO_DATA, "wotiti.log")
        _log_lbl = Label(dev_frame, text="Logdatei: wotiti.log (im Datenordner)", **lbl)
        _log_lbl.grid(row=0, column=0, sticky="w")
        _ToolTip(_log_lbl, log_path)

        def _open_log():
            try:
                if sys.platform.startswith("win"):
                    os.startfile(log_path)  # noqa: S606
                else:
                    subprocess.Popen(["xdg-open", log_path])
            except Exception as e:  # noqa: BLE001
                messagebox.showwarning("Log öffnen", f"Logdatei konnte nicht geöffnet werden: {e}", parent=win)

        Button(dev_frame, text="Log öffnen", command=_open_log, **btn).grid(row=0, column=1, sticky="e", padx=(8, 0))
        dev_frame.grid_columnconfigure(0, weight=1)

        # ── Speichern / Abbrechen ──
        # VOR den Sektionen packen: pack beschneidet bei zu kleinem Fenster die
        # zuletzt gepackten Widgets zuerst — nur so bleibt die Buttonleiste am
        # unteren Rand (side="bottom") immer sichtbar.
        action_frame = Frame(win, bg="#C0C0C0")
        action_frame.pack(side="bottom", fill="x", padx=10, pady=(10, 10))

        body.pack(side="top", fill="both", expand=True, padx=10)
        _show_page()

        def _save():
            new_db = db_var.get().strip()
            new_port = port_var.get().strip()
            # Phase 2.1: Bei laufender Session/Pause DB-Pfad-Wechsel hart ablehnen.
            # LIVE prüfen, nicht das beim Öffnen eingefrorene sessions_active:
            # Session oder Pause kann gestartet worden sein, während der Dialog
            # offen war.
            tracking_live = any(self.app.session_active.values()) or self.app._break_active
            db_would_change = bool(new_db) and os.path.abspath(new_db) != os.path.abspath(self.app._db_path)
            if tracking_live and db_would_change:
                messagebox.showwarning(
                    "Session aktiv",
                    "DB-Pfad kann nicht gewechselt werden, solange eine Session oder Pause läuft.",
                    parent=win,
                )
                return
            # Tippfehler im (frei editierbaren) Pfad legte früher still eine
            # neue, leere DB an und schrieb sie in die Config — wie beim
            # »Laden« erst nachfragen.
            if (
                db_would_change
                and not os.path.isfile(new_db)
                and not messagebox.askyesno(
                    "Datenbank nicht gefunden",
                    f"Unter diesem Pfad gibt es keine Datenbank:\n{new_db}\n\nNeue, leere Datenbank anlegen?",
                    parent=win,
                )
            ):
                return
            if not new_port.isdigit() or not (1024 <= int(new_port) <= 65535):
                messagebox.showwarning("Ungültiger Port", "Port muss zwischen 1024 und 65535 liegen.", parent=win)
                return

            # Range-Validierung gegen die Single Source of Truth (POMODORO_INT_RANGES),
            # damit getippte Werte nicht gespeichert und beim nächsten Start still
            # auf den Default zurückgesetzt werden (POM-03).
            numeric_fields = [
                (pomodoro_work_var.get().strip(), "Arbeitszeit", "pomodoro_work_minutes"),
                (pomodoro_break_var.get().strip(), "Kurze Pause", "pomodoro_break_minutes"),
                (pomodoro_long_break_var.get().strip(), "Lange Pause", "pomodoro_long_break_minutes"),
                (pomodoro_every_var.get().strip(), "Lange Pause alle N", "pomodoro_long_break_every"),
            ]
            for value, label, cfg_key in numeric_fields:
                lo, hi, _ = POMODORO_INT_RANGES[cfg_key]
                if not value.isdigit() or not (lo <= int(value) <= hi):
                    messagebox.showwarning(
                        "Ungültiger Wert", f"{label} muss zwischen {lo} und {hi} liegen.", parent=win
                    )
                    return

            targets = [_parse_target(v.get()) for v in target_vars]
            if any(t is None for t in targets):
                page_var.set("Erfassung")
                _show_page()
                messagebox.showwarning(
                    "Ungültige Sollzeit", "Sollzeit je Tag als 8, 7,5 oder 7:30 eingeben (0–24 h).", parent=win
                )
                return
            bal_start_raw = balance_start_var.get().strip()
            bal_start = parse_ui_date(bal_start_raw) if bal_start_raw else None
            bal_hours = _parse_balance_hours(balance_hours_var.get())
            if (bal_start_raw and bal_start is None) or bal_hours is None:
                page_var.set("Erfassung")
                _show_page()
                messagebox.showwarning(
                    "Ungültige Gleitzeit",
                    "Gleitzeit ab als TT.MM.JJJJ (leer = aus), Anfangssaldo z. B. als 7:30 oder -2,5 eingeben.",
                    parent=win,
                )
                return
            remind_window = remind_window_var.get().strip()
            if remind_no_timer_var.get() and parse_time_range(remind_window) is None:
                page_var.set("Erfassung")
                _show_page()
                messagebox.showwarning(
                    "Ungültiges Zeitfenster",
                    "Zeitfenster für die Erinnerung z. B. als 08:00-18:00 eingeben.",
                    parent=win,
                )
                return
            backup_keep_raw = backup_keep_var.get().strip()
            if not backup_keep_raw.isdigit() or not (1 <= int(backup_keep_raw) <= 365):
                messagebox.showwarning("Ungültiger Wert", "Backups: 1 bis 365 Tage aufbewahren.", parent=win)
                return
            backup_dir = backup_dir_var.get().strip()
            if backup_dir and not os.path.isdir(backup_dir):
                try:
                    os.makedirs(backup_dir, exist_ok=True)
                except OSError as e:
                    messagebox.showwarning(
                        "Backup-Ordner", f"Ordner kann nicht angelegt werden:\n{backup_dir}\n{e}", parent=win
                    )
                    return
            try:
                ai_cfg = _ai_config_from_form()
            except ai_assist.AIError as e:
                messagebox.showwarning("API-Schlüssel", str(e), parent=win)
                return

            idle_timeout_raw = idle_timeout_var.get().strip()
            if not idle_timeout_raw.isdigit() or int(idle_timeout_raw) > 1440:
                # Obergrenze wie _validate_config — sonst würde ein zu großer
                # Wert gespeichert und beim nächsten Start still auf 120 gesetzt.
                messagebox.showwarning(
                    "Ungültiger Wert", "Idle-Timeout muss zwischen 0 und 1440 Minuten liegen (0 = aus).", parent=win
                )
                return

            # Feiertags-Region prüfen: ein unbekannter Code (z. B. Tippfehler)
            # schaltete sonst ALLE Feiertage ab, auch die bundesweiten.
            hol_country = holiday_country_var.get().strip().upper() or "DE"
            hol_subdiv = _subdiv_code()
            hol_mod = _try_import_holidays()
            if hol_mod is not None:
                try:
                    hol_mod.country_holidays(hol_country, subdiv=hol_subdiv or None)
                except Exception:  # noqa: BLE001 — NotImplementedError/KeyError je nach Version
                    messagebox.showwarning(
                        "Ungültige Feiertags-Region",
                        f"Land »{hol_country}« / Region »{hol_subdiv}« ist unbekannt.\n"
                        "Beispiele: DE / NW, BY, BW, HE, NI (leer = nur bundesweite Feiertage).",
                        parent=win,
                    )
                    return

            note_lines_raw = note_lines_var.get().strip()
            if not note_lines_raw.isdigit() or not (1 <= int(note_lines_raw) <= 6):
                messagebox.showwarning(
                    "Ungültiger Wert", "Notizfeld-Höhe muss zwischen 1 und 6 Zeilen liegen.", parent=win
                )
                return

            raw_sound_path = sound_file_entry.get().strip() or "sounds/StartupSound.wav"
            sound_path = raw_sound_path.replace("\\", "/")
            if os.path.isabs(sound_path):
                try:
                    sound_path = os.path.relpath(sound_path, PATH_TO_DATA).replace("\\", "/")
                except ValueError:
                    messagebox.showwarning(
                        "Ungültiger Sound-Pfad",
                        "Bitte einen relativen Pfad unterhalb von data/ verwenden (z. B. sounds/StartupSound.wav).",
                        parent=win,
                    )
                    return

            new_config = {
                **self.app.config,
                "database_path": new_db if new_db else self.app._db_path,
                "default_user": default_user_var.get().strip() or self.app.config.get("default_user") or "Benutzer",
                "default_project": (dp if (dp := default_proj_var.get().strip()) and dp != LAST_PROJECT_LABEL else ""),
                "dashboard_port": int(new_port),
                "theme": theme_var.get(),
                "pomodoro_enabled": bool(pomodoro_enabled_var.get()),
                "pomodoro_work_minutes": int(pomodoro_work_var.get().strip()),
                "pomodoro_break_minutes": int(pomodoro_break_var.get().strip()),
                "pomodoro_long_break_minutes": int(pomodoro_long_break_var.get().strip()),
                "pomodoro_long_break_every": int(pomodoro_every_var.get().strip()),
                "pomodoro_auto_break": bool(pomodoro_auto_var.get()),
                "pomodoro_sound_enabled": bool(pomodoro_sound_enabled_var.get()),
                "pomodoro_sound_local_path": sound_path,
                "idle_timeout_minutes": int(idle_timeout_raw),
                "note_field_max_lines": int(note_lines_raw),
                "holiday_country": hol_country,
                "holiday_subdiv": hol_subdiv,
                "entry_list_chronological": bool(entry_chrono_var.get()),
                "exclude_weekends_in_averages": bool(exclude_weekends_var.get()),
                "include_holidays_in_exclusion": bool(include_holidays_var.get()),
                "target_hours": [float(t) for t in targets],
                "balance_start_date": bal_start.strftime("%Y-%m-%d") if bal_start else "",
                "balance_start_hours": float(bal_hours),
                "remind_no_timer": bool(remind_no_timer_var.get()),
                "remind_window": remind_window,
                "remind_transfer": bool(remind_transfer_var.get()),
                "remind_missing": bool(remind_missing_var.get()),
                "arbzg_hints": bool(arbzg_var.get()),
                "transfer_round_minutes": next((m for m, t in _round_labels.items() if t == round_combo.get()), 0),
                "transfer_round_mode": next(
                    (m for m, t in _mode_labels.items() if t == round_mode_combo.get()), "nearest"
                ),
                "transfer_time_format": next((m for m, t in _fmt_labels.items() if t == fmt_combo.get()), "hm"),
                "backup_dir": backup_dir,
                "backup_keep": int(backup_keep_raw),
                **ai_cfg,
            }
            autostart_changed = autostart_supported() and bool(autostart_var.get()) != get_autostart()
            if autostart_changed and not set_autostart(bool(autostart_var.get())):
                self.app.write("Autostart konnte nicht geändert werden — Details im Log.", error=True)
            prev_port = int(self.app.config.get("dashboard_port", 8052))
            # Vor dem Überschreiben von app.config merken: die Hauptauswahl
            # wird unten nur bei GEÄNDERTEN Standards neu gesetzt.
            defaults_changed = any(
                (new_config.get(k) or "") != (self.app.config.get(k) or "") for k in ("default_user", "default_project")
            )
            # Getippte, ungespeicherte Notiz sichern, bevor ein DB-Wechsel sie
            # in die NEUE Datenbank schreiben würde.
            self.app._flush_pending_note()
            if self.app._save_config_safe(new_config):
                logger.info(
                    "Einstellungen gespeichert: theme=%s, port=%s, db=%s",
                    new_config["theme"],
                    new_config["dashboard_port"],
                    new_config["database_path"],
                )
            self.app.config = new_config
            was_pomodoro_enabled = self.app.pomodoro_enabled
            self.app.pomodoro_enabled = bool(new_config.get("pomodoro_enabled", False))
            self.app.pomodoro_work_minutes = int(new_config.get("pomodoro_work_minutes", 25))
            self.app.pomodoro_break_minutes = int(new_config.get("pomodoro_break_minutes", 5))
            self.app.pomodoro_long_break_minutes = int(new_config.get("pomodoro_long_break_minutes", 15))
            self.app.pomodoro_long_break_every = int(new_config.get("pomodoro_long_break_every", 4))
            self.app.pomodoro_auto_break = bool(new_config.get("pomodoro_auto_break", True))
            self.app.pomodoro_sound_enabled = bool(new_config.get("pomodoro_sound_enabled", True))
            self.app.pomodoro_sound_local_path = str(
                new_config.get("pomodoro_sound_local_path", "sounds/StartupSound.wav")
            ).strip()
            self.app.idle_timeout_minutes = int(new_config.get("idle_timeout_minutes", 60))
            self.app._autosize_note_entry()
            self.app._sync_ai_menu()
            self.app._preload_sound()

            self.app._reconcile_pomodoro_runtime(was_pomodoro_enabled)

            # Switch database if changed — Pfadvergleich per abspath wie beim
            # Live-Session-Guard oben: eine andere SCHREIBWEISE desselben
            # Pfads (./-Präfix, ..-Segment) passiert sonst den Guard, würde
            # hier aber als „geändert" gelten und _open_database (inklusive
            # close_stale_sessions!) auf die laufende Session loslassen.
            old_path = self.app._db_path
            db_changed = os.path.abspath(new_config["database_path"]) != os.path.abspath(old_path)
            if db_changed and self.app._open_database(new_config["database_path"]):
                self.app.write(f"Datenbank gewechselt: {self.app._db_path}")
                logger.info("Datenbank gewechselt: %s → %s", old_path, self.app._db_path)
            elif db_changed:
                # Öffnen fehlgeschlagen: den kaputten Pfad nicht in der Config
                # stehen lassen (sonst startet die App beim nächsten Mal damit).
                new_config["database_path"] = old_path
                self.app._save_config_safe(new_config)
                if os.path.isfile(old_path):
                    self.app._open_database(old_path)
                db_changed = False

            self.app._combobox_dirty = True
            self.app._refresh_comboboxes(force=True)
            # Auswahl nur umstellen, wenn sich die Standards (oder die DB)
            # geändert haben — sonst setzte jedes Speichern die gerade
            # gewählte Auswahl zurück. Und NUR ohne laufende Session/Pause:
            # Pause/Stop arbeiten über die Comboboxen — ein stilles Umschalten
            # würde sie vom laufenden (Benutzer, Projekt)-Paar wegdrehen.
            if (
                (defaults_changed or db_changed)
                and not any(self.app.session_active.values())
                and not self.app._break_active
            ):
                self.app._select_defaults()
            # Nach DB-Wechsel auf den jüngsten Tag mit Daten springen, damit die
            # neue Datenbank sofort sichtbar geladen ist (nicht auf einem leeren Tag).
            if db_changed:
                self.app._jump_to_latest_data_date(self.app.name_entry.get().strip())
            self.app._force_date_refresh()

            # Nur melden, wenn der Port wirklich geändert wurde — _stats_port
            # ist der tatsächlich belegte Port (Ausweichen bei Belegung) und
            # wich sonst bei JEDEM Speichern vom konfigurierten ab.
            if int(new_port) != prev_port:
                self.app.write(f"Port-Änderung ({prev_port} → {new_port}) wird beim nächsten App-Start wirksam.")

            win.destroy()

        Button(action_frame, text="Speichern", command=_save, **btn).pack(side="left", padx=(0, 10))
        Button(action_frame, text="Abbrechen", command=win.destroy, **btn).pack(side="left")
        Button(action_frame, text="Über WoTITI", command=lambda: self.app._open_about(win), **btn).pack(side="right")

        # Phase 2.6: Esc = Abbrechen.
        win.bind("<Escape>", lambda _e: win.destroy())

        # Fenster an den tatsächlichen Inhalt anpassen und zentrieren. reqheight
        # spiegelt die plattformspezifischen Font-Metriken wider, sodass nichts
        # gestaucht und nichts (v.a. die Buttonleiste) abgeschnitten wird.
        win.update_idletasks()
        w = max(560, win.winfo_reqwidth())
        h = win.winfo_reqheight()
        sh = win.winfo_screenheight()
        h = min(h, sh - 80)  # nie höher als der Bildschirm
        x = self.app.master.winfo_x() + (self.app.master.winfo_width() - w) // 2
        y = max(0, self.app.master.winfo_y() + (self.app.master.winfo_height() - h) // 2)
        win.geometry(f"{w}x{h}+{x}+{y}")
        win.minsize(w, min(h, 560))
        self.app._show_modal(win)
