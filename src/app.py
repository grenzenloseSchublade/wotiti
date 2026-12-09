import contextlib
import logging
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from datetime import date, datetime, timedelta
from shutil import which
from tkinter import (
    END,
    VERTICAL,
    BooleanVar,
    Button,
    Canvas,
    Checkbutton,
    E,
    Entry,
    Frame,
    Label,
    Menu,
    Scrollbar,
    StringVar,
    Text,
    Toplevel,
    W,
    messagebox,
)
from tkinter.ttk import Combobox

if sys.platform.startswith("win"):
    import winsound
else:
    winsound = None

from day_list import DayListView
from db_helper import (
    DATE_FORMAT,
    TIMESTAMP_FORMAT,
    UI_DATE_FORMAT,
    _timestamp_window,
    backup_database_daily,
    calculate_daily_break_duration,
    calculate_daily_duration,
    calculate_duration,
    check_project,
    check_user,
    clear_heartbeat,
    close_stale_breaks,
    close_stale_sessions,
    compute_last_n_days_hours_by_project,
    create_break_events_table,
    create_connection,
    create_events_table,
    create_main_table,
    delete_session,
    fetch_day_events,
    fetch_events_by_ids,
    find_overlapping_sessions,
    get_absences_for_range,
    get_all_projects,
    get_all_users,
    get_daily_meta,
    get_daily_meta_for_range,
    get_first_event_date,
    get_last_stop_on_day,
    get_latest_open_start,
    get_open_break,
    get_recent_notes,
    log_break_start,
    log_break_stop,
    log_start,
    log_stop,
    migrate_legacy_user_tables,
    migrate_projects_to_table,
    migrate_repair_dates,
    read_heartbeat,
    rename_project,
    restore_events,
    set_archived,
    set_daily_note,
    set_daily_transferred,
    update_event,
    validate_event_pair,
    write_heartbeat,
)
from idle_monitor import get_idle_seconds
from month_view import missing_workdays
from settings_dialog import SettingsDialog
from transfer_view import AiTextDialog, TransferDialog, transfer_rows
from ui_widgets import (  # noqa: F401  (Re-Export für bestehende Importe)
    WEEK_PROJECT_COLORS,
    _ToolTip,
    bind_type_ahead,
    bind_word_navigation,
    project_color,
    resolve_project_color,
)
from utils import (
    APP_AUTHOR,
    APP_LICENSE,
    APP_VERSION,
    DATABASE_PATH,
    PATH_TO_DATA,
    PATH_TO_SOUNDS,
    clamp_note,
    effective_day_target,
    elapsed_seconds,
    fmt_hours_hm,
    load_config,
    note_word_count,
    parse_clock,
    parse_duration_minutes,
    parse_time_range,
    parse_ui_date,
    prewarm_holiday_cache,
    refresh_autostart,
    round_hours_to_minutes,
    save_config,
    target_hours_for,
)
from week_view import WeekView

logger = logging.getLogger(__name__)

# Erlaubte Zeichen für neu angelegte Benutzer-/Projektnamen (\w = auch
# Unicode-Buchstaben wie Umlaute). Projekt-/Benutzerauswahl ist eine reine
# Dropdown-Liste (readonly) — Neues entsteht nur über die Anlegen-Dialoge.
NAME_PATTERN = re.compile(r"^[\w\-\s]+$")

# Standby-Erkennung: Klafft zwischen zwei Timer-Ticks die Wanduhr um mehr als
# diese Spanne weiter auseinander als die Monotonic-Uhr, war das System im
# Suspend/Hibernate — die laufende Session wird dann rückdatiert gestoppt.
# 180 s liegt komfortabel über jedem normalen UI-Stall (der beide Uhren
# gleichermaßen anhält und daher gap ≈ 0 ergibt).
SUSPEND_GAP_SECONDS = 180

# Maximale Zeilen der In-App-Konsole (älteste werden verworfen).
CONSOLE_MAX_LINES = 500

# Fenstertitel je Timer-Zustand — so ist der Zustand auch in Taskleiste und
# Alt-Tab-Umschalter ablesbar, ohne das Fenster in den Vordergrund zu holen.
# Glyphen wie auf den Start-/Pause-Buttons (▶ / ▮▮).
WINDOW_TITLE_IDLE = "WoTITI - Work Time Timer"
WINDOW_TITLE_RUNNING = "▶ Läuft – WoTITI"
WINDOW_TITLE_BREAK = "▮▮ Pause – WoTITI"

# Heartbeat-Intervall: bei offener Session persistiert der Timer-Tick ca.
# minütlich einen last_seen-Zeitstempel — nach Absturz/SIGKILL schließt
# close_stale_sessions den verwaisten Start auf diesen Zeitpunkt statt mit
# Null-Dauer (max. ~1 min Verlust statt der ganzen Session).
HEARTBEAT_INTERVAL_SECONDS = 60

# Health-Endpunkt des Statistik-Dashboards (siehe stats_dashboard.py). Ein
# nackter TCP-Connect würde jeden fremden Lauscher als "Dashboard läuft"
# werten — erst die erwartete HTTP-Antwort zählt.
DASHBOARD_HEALTH_PATH = "/wotiti-health"
DASHBOARD_HEALTH_BODY = b"wotiti-dashboard-ok"


def _dashboard_http_ok(port: int, timeout: float = 0.5) -> bool:
    """Prüft per HTTP, ob auf *port* wirklich das WoTITI-Dashboard antwortet."""
    url = f"http://127.0.0.1:{port}{DASHBOARD_HEALTH_PATH}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status == 200 and DASHBOARD_HEALTH_BODY in resp.read(64)
    except Exception:
        return False


def _suspend_excluding_monotonic() -> float:
    """Monotone Uhr in Sekunden, die während Standby/Hibernate STEHT.

    Linux/macOS: ``time.monotonic()`` (CLOCK_MONOTONIC) erfüllt das bereits.
    Windows: ``time.monotonic()`` basiert auf GetTickCount64 und zählt die
    Schlafzeit mit; QueryUnbiasedInterruptTime (100-ns-Einheiten) nicht.
    Fallback bei ctypes-Fehlern: ``time.monotonic()``.
    """
    if sys.platform == "win32":
        try:
            import ctypes

            val = ctypes.c_ulonglong(0)
            if ctypes.windll.kernel32.QueryUnbiasedInterruptTime(ctypes.byref(val)):
                return val.value / 10_000_000
        except Exception:  # noqa: BLE001 — nie den Timer-Tick reißen
            pass
    return time.monotonic()


# Wortlimit einer Notiz (muss zu clamp_note passen).
NOTE_MAX_WORDS = 44
_WEEKDAYS_DE = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")


class App:
    def __init__(self, master, stats_port=None, start_stats_dashboard=None):
        self.master = master
        self._ui_thread = threading.current_thread()
        self._stats_port = stats_port
        # Lazy-Start-Callback für das Dashboard (siehe main.py); None in Tests.
        self._start_stats_dashboard = start_stats_dashboard
        self._stats_dashboard_pending = False
        self.config = load_config()
        self._db_path = self.config.get("database_path", DATABASE_PATH)
        refresh_autostart()
        # Feiertags-Cache im Hintergrund vorwärmen — der erste is_holiday-Aufruf
        # (Wochenansicht) würde sonst Import + Jahres-Map im UI-Thread aufbauen.
        prewarm_holiday_cache(
            self.config.get("holiday_country", "DE") or "DE",
            self.config.get("holiday_subdiv", "") or None,
        )
        self._mini_mode = False
        self._closing = False
        # Letzte rückgängig machbare Aktion: (Beschreibung, Callable) oder None.
        # Undo statt Rückfrage (NN/g, Microsoft UX): Löschen passiert sofort,
        # die Statusleiste bietet „Rückgängig" an (Strg+Z).
        self._undo_action: tuple[str, object, object] | None = None
        # Erinnerungen (kein Timer / offene Übertragungen) — siehe _maybe_remind.
        self._reminder_checked_ts = 0.0
        self._timer_seen_running_ts = time.time()
        self._last_no_timer_reminder = 0.0
        self._transfer_reminded_on = None
        self._missing_reminded_on = None
        # Optionale Aktion zum Statusleisten-Hinweis: (Linktext, Callable).
        self._status_action = None
        self._transfer_dialog = None
        self._status_info_after_id = None
        self._drag_data = {"x": 0, "y": 0}
        self._combobox_dirty = True
        self._cached_users = []
        self._cached_projects = []
        self._full_geometry = ""
        self._mini_width = 300
        self._mini_height = 75
        self._mini_last_position = str(self.config.get("mini_window_position", "")).strip()
        self._break_active = False
        self._break_end_ts = 0.0
        self._break_started_ts = 0.0
        self._current_break_kind = "short"
        self._current_break_source = "pomodoro_break"
        self._pomodoro_cycles = 0
        self._session_started_ts = 0.0
        # Wanduhr-Zeit des letzten geschriebenen last_seen-Heartbeats.
        self._last_heartbeat_ts = 0.0
        self._pomodoro_work_deadline_ts = 0.0
        self._paused_pomodoro_remaining_seconds = 0
        self._last_break_project = None
        self._last_break_user = None
        self._total_update_counter = 0
        # Handle des anstehenden Timer-Ticks (update_timer_realtime). Erlaubt das
        # adaptive Reschedule-Intervall (1 s aktiv / langsamer im Leerlauf) und
        # ein sofortiges Neu-Ticken beim Übergang Leerlauf→aktiv.
        self._timer_after_id = None
        # Referenzwerte des letzten Timer-Ticks für die Standby-Erkennung
        # (siehe _check_suspend_gap).
        self._last_tick_wall = time.time()
        self._last_tick_monotonic = _suspend_excluding_monotonic()
        # Kalendertag des letzten Timer-Ticks — erkennt den Tageswechsel um
        # Mitternacht (siehe _check_day_rollover).
        self._timer_last_date = datetime.today().date()
        self._last_date_view_input_cache = None
        self._date_entry_normal_bg = "#FFFFFF"
        self._date_entry_past_bg = "#FFFACD"
        self._date_entry_invalid_bg = "#FFCCCC"
        self._db_dirty = False
        self._db_dirty_since: float = 0.0
        # Cache der gespeicherten Tagesdauer (ohne laufende Live-Session), damit
        # nicht jede Sekunde die DB gescannt werden muss. Wird bei DB-Änderungen
        # und Datums-/Projektwechsel invalidiert.
        self._daily_dur_cache_key: tuple | None = None
        self._daily_dur_cache_val: float = 0.0
        # Caches für die (alle 30 s aktualisierten) Total-/Pausen-Labels, damit
        # nicht jedes Mal die gesamte Events-/Break-Tabelle gescannt wird.
        self._total_cache_key: tuple | None = None
        self._total_cache_val: float = 0.0
        self._break_cache_key: tuple | None = None
        self._break_cache_val: float = 0.0
        # Tag-/KW-Zeile der Timer-Kachel: gespeicherte Stunden der ISO-Woche
        # ({iso: {project: hours}}, ohne Live-Anteil) je (Benutzer, Montag).
        self._tile_week_cache_key: tuple | None = None
        self._tile_week_cache_val: dict = {}
        self._timer_state_text = "Leerlauf"
        os.makedirs(PATH_TO_SOUNDS, exist_ok=True)

        # Pomodoro settings (persisted in config)
        self.pomodoro_enabled = bool(self.config.get("pomodoro_enabled", False))
        self.pomodoro_work_minutes = int(self.config.get("pomodoro_work_minutes", 25))
        self.pomodoro_break_minutes = int(self.config.get("pomodoro_break_minutes", 5))
        self.pomodoro_long_break_minutes = int(self.config.get("pomodoro_long_break_minutes", 15))
        self.pomodoro_long_break_every = int(self.config.get("pomodoro_long_break_every", 4))
        self.pomodoro_auto_break = bool(self.config.get("pomodoro_auto_break", True))
        self.pomodoro_sound_enabled = bool(self.config.get("pomodoro_sound_enabled", True))
        self.pomodoro_sound_local_path = str(
            self.config.get("pomodoro_sound_local_path", "sounds/StartupSound.wav")
        ).strip()
        self._cached_sound_path = ""
        self._cached_sound_player = ""

        # Auto-Stop bei systemweiter Inaktivität (0 = deaktiviert).
        self.idle_timeout_minutes = int(self.config.get("idle_timeout_minutes", 60))
        self._idle_check_counter = 0

        master.title(WINDOW_TITLE_IDLE)
        master.configure(bg="#C0C0C0")

        # Restore last window geometry when available, fallback to centered.
        # Validate that saved position is within visible screen bounds.
        saved_geometry = str(self.config.get("window_geometry", "")).strip()
        geo_match = re.match(r"^(\d+)x(\d+)\+(\d+)\+(\d+)$", saved_geometry)
        sx = master.winfo_screenwidth()
        sy = master.winfo_screenheight()
        if geo_match:
            sw, sh, gx, gy = (int(g) for g in geo_match.groups())
            # Accept if at least 100px of the window is visible on screen
            if gx + 100 <= sx and gy + 100 <= sy:
                master.geometry(saved_geometry)
            else:
                # Saved position is off-screen — recenter at the default size
                # (not the full screen size — that would maximize the window).
                w, h = 720, 540
                x = max(0, (sx - w) // 2)
                y = max(0, (sy - h) // 2)
                master.geometry(f"{w}x{h}+{x}+{y}")
        else:
            w, h = 720, 540
            x = max(0, (sx - w) // 2)
            y = max(0, (sy - h) // 2)
            master.geometry(f"{w}x{h}+{x}+{y}")
        master.minsize(640, 500)

        # Make the window resizable
        master.grid_rowconfigure(0, weight=1)
        master.grid_columnconfigure(0, weight=1)

        # Main frame
        self.frame = Frame(master, bg="#C0C0C0")
        self.frame.grid(padx=10, pady=10, sticky="nsew")

        # --- Shared configs ---
        button_config = {
            "bg": "#D4D0C8",
            "fg": "black",
            "font": ("MS Sans Serif", 10),
            "relief": "raised",
            "borderwidth": 2,
        }
        label_config = {"bg": "#C0C0C0", "fg": "black", "font": ("MS Sans Serif", 10)}
        entry_config = {"bg": "#FFFFFF", "fg": "black", "font": ("MS Sans Serif", 10)}

        # =====================================================
        # Menüleiste (nativ) — seltene Aktionen raus aus der Buttonzeile.
        # =====================================================
        self._build_menubar(master)

        # =====================================================
        # ROW 0: Primary action buttons (Start / Pause / Stop / Mini)
        # =====================================================
        self.button_frame = Frame(self.frame, bg="#C0C0C0")
        self.button_frame.grid(row=0, column=0, columnspan=6, pady=5, padx=5, sticky="ew")

        # Start button - prominent, green tint
        self.start_button = Button(
            self.button_frame,
            text="\u25b6 Start",
            height=2,
            width=8,
            command=self.start_session,
            bg="#D4D0C8",
            fg="black",
            font=("MS Sans Serif", 10, "bold"),
            activebackground="#90EE90",
            relief="raised",
            borderwidth=2,
        )
        self.start_button.grid(row=0, column=0, pady=5, padx=3, sticky=W + E)
        _ToolTip(self.start_button, "Start (Strg+S)")

        # Pause button - toggle pause/resume
        self.pause_button = Button(
            self.button_frame,
            text="\u25ae\u25ae Pause",
            height=2,
            width=8,
            command=self.pause_session,
            bg="#A9A9A9",
            fg="black",
            font=("MS Sans Serif", 10, "bold"),
            activebackground="#FFD700",
            relief="raised",
            borderwidth=2,
            state="disabled",
        )
        self.pause_button.grid(row=0, column=1, pady=5, padx=3, sticky=W + E)
        _ToolTip(self.pause_button, "Pause (Strg+P)")

        # Stop button - ends session completely
        self.stop_button = Button(
            self.button_frame,
            text="\u25a0 Stop",
            height=2,
            width=8,
            command=self.stop_session,
            bg="#A9A9A9",
            fg="black",
            font=("MS Sans Serif", 10, "bold"),
            activebackground="#FF6B6B",
            relief="raised",
            borderwidth=2,
            state="disabled",
        )
        self.stop_button.grid(row=0, column=2, pady=5, padx=3, sticky=W + E)
        _ToolTip(self.stop_button, "Stop (Strg+E)")

        # Separator
        self.button_separator = Frame(self.button_frame, width=10, bg="#C0C0C0")
        self.button_separator.grid(row=0, column=3, padx=2)

        self.mini_button = Button(
            self.button_frame, text="\u25bd Mini", command=self._toggle_mini_mode, **button_config
        )
        self.mini_button.grid(row=0, column=4, pady=5, padx=3, sticky=W + E)
        _ToolTip(self.mini_button, "Mini-Modus (Strg+M)")

        # Configure button frame columns — nur noch die Primäraktionen sind
        # Buttons; alles Seltene (Auswertung, Einstellungen, DB-Wechsel, Über)
        # lebt in der Menüleiste (siehe _build_menubar).
        self.button_frame.grid_columnconfigure(0, weight=2)
        self.button_frame.grid_columnconfigure(1, weight=2)
        self.button_frame.grid_columnconfigure(2, weight=2)
        self.button_frame.grid_columnconfigure(3, weight=0)
        self.button_frame.grid_columnconfigure(4, weight=1)

        # =====================================================
        # ROW 1: Entry frame (Name, Datum, Projekt)
        # =====================================================
        self.entry_frame = Frame(self.frame, bg="#C0C0C0", border=2, relief="sunken", padx=2, pady=2)
        self.entry_frame.grid(row=1, column=0, columnspan=6, pady=5, padx=5, sticky="ew")

        # Name label and combobox
        self.name_label = Label(self.entry_frame, text="Benutzer:", **label_config)
        self.name_label.grid(row=0, column=0, pady=5, padx=3, sticky="w")
        # readonly = Dropdown-Liste (Win32-Richtlinie für eine feste Auswahl):
        # kein Freitext, der nie übernommen, aber teils gelesen würde. Neue
        # Benutzer über Rechtsklick bzw. Datei → »Neuer Benutzer...«.
        self.name_entry = Combobox(self.entry_frame, font=("MS Sans Serif", 10), width=14, state="readonly")
        self.name_entry.grid(row=0, column=1, pady=5, padx=3, sticky="ew")
        self.name_entry.set("Hans")
        self.name_entry.bind("<<ComboboxSelected>>", self._on_name_selected)
        self.name_entry.bind("<Button-3>", self._show_user_menu)
        bind_type_ahead(self.name_entry, self._on_name_selected)

        # Datum: Label + Tag-Stepper (<) Eingabe (>) in einem Sub-Frame, damit die
        # drei Elemente zusammen bleiben und die Spaltenaufteilung unverändert ist.
        self.date_label = Label(self.entry_frame, text="Datum:", **label_config)
        self.date_label.grid(row=0, column=2, pady=5, padx=3, sticky="w")
        date_frame = Frame(self.entry_frame, bg="#C0C0C0")
        date_frame.grid(row=0, column=3, pady=5, padx=3, sticky="ew")
        self.date_prev_button = Button(
            date_frame, text="<", width=2, command=lambda: self._step_date(-1), **button_config
        )
        self.date_prev_button.pack(side="left")
        _ToolTip(self.date_prev_button, "Ein Tag zurück")
        self.date_entry = Entry(date_frame, **entry_config, width=11)
        self.date_entry.pack(side="left", fill="x", expand=True, padx=2)
        self.date_entry.insert(0, str(datetime.today().strftime(UI_DATE_FORMAT)))
        self._last_date_view_input_cache = self.date_entry.get().strip()
        self.date_entry.bind("<Return>", self._on_date_changed)
        self.date_entry.bind("<FocusOut>", self._on_date_changed)
        _ToolTip(self.date_entry, "Datum: 26.05.2026, 26-05-2026 oder kurz 26.5. · Strg+←/→: Tag zurück/vor")
        self.date_next_button = Button(
            date_frame, text=">", width=2, command=lambda: self._step_date(1), **button_config
        )
        self.date_next_button.pack(side="left")
        _ToolTip(self.date_next_button, "Ein Tag vor")

        # Heute button
        self.heute_button = Button(self.entry_frame, text="Heute", command=self.set_today_date, **button_config)
        self.heute_button.grid(row=0, column=4, pady=5, padx=3, sticky="ew")

        # Projekt-Zeile: eigene, volle Breite — das Projekt ist der wichtigste
        # Kontext (Timer, Notiz, Übertragen-Status hängen daran); in der
        # früheren Kopfzeile wurde es als schmalste Spalte abgeschnitten.
        self.project_label = Label(self.entry_frame, text="Projekt:", **label_config)
        self.project_label.grid(row=1, column=0, pady=(0, 5), padx=3, sticky="w")
        # Combobox + »Neu...« teilen sich die Spalten 1–3 in einem Sub-Frame —
        # das Raster der Zeile (Spalte 4 = »+ Eintrag«) bleibt unverändert.
        project_cell = Frame(self.entry_frame, bg="#C0C0C0")
        project_cell.grid(row=1, column=1, columnspan=3, pady=(0, 5), padx=3, sticky="ew")
        # readonly = Dropdown-Liste: nur bestehende, sichtbare Projekte; Tippen
        # springt per Anfangsbuchstabe (bind_type_ahead) statt Freitext.
        self.project_entry = Combobox(project_cell, font=("MS Sans Serif", 10), width=14, state="readonly")
        self.project_entry.pack(side="left", fill="x", expand=True)
        self.project_entry.set("1")
        self._last_valid_project = "1"
        self.project_entry.bind("<<ComboboxSelected>>", self._on_project_selected)
        bind_type_ahead(self.project_entry, self._on_project_selected)
        # Rechtsklick = Projekt-Aktionen (Umbenennen/Zusammenführen, Ausblenden,
        # Neu) — Explorer-Konvention, statt tief in den Einstellungen.
        self.project_entry.bind("<Button-3>", self._show_project_menu)
        _ToolTip(
            self.project_entry,
            "Projekt wählen (Anfangsbuchstabe tippen springt) · läuft eine Session, wird direkt umgeschaltet"
            " · Rechtsklick: umbenennen, ausblenden",
        )
        # Anlegen per eigenem Button statt Sentinel-Eintrag in der Liste
        # (Win32: aus einer Listenauswahl keine Dialoge öffnen).
        self.new_project_button = Button(project_cell, text="Neu...", command=self._add_project_dialog, **button_config)
        self.new_project_button.pack(side="left", padx=(3, 0))
        _ToolTip(self.new_project_button, "Neues Projekt anlegen")

        # "+ Eintrag": legt eine Session für das gewählte Datum nachträglich an
        # (vergessener Start/Stop). Für Zukunftsdaten ausgeblendet. Steht in
        # derselben Spalte wie "Heute" — die Spalte ist damit nie leer und
        # kollabiert beim Aus-/Einblenden nicht (kein Reflow der Zeile).
        self.add_event_button = Button(
            self.entry_frame, text="+ Eintrag", command=self.add_manual_event, **button_config
        )
        _ToolTip(self.add_event_button, "Zeit für dieses Datum nachtragen (Strg+Umschalt+N)")
        self.add_event_button.grid(row=1, column=4, pady=(0, 5), padx=3, sticky="ew")
        self.add_event_button.grid_remove()

        # Spalten: Benutzer (1) und Datum (3) stretchen; Spalte 4 trägt
        # Heute / + Eintrag / übertragen untereinander.
        for col in range(5):
            if col == 3:
                self.entry_frame.grid_columnconfigure(col, weight=1, minsize=80)
            elif col == 1:
                self.entry_frame.grid_columnconfigure(col, weight=2, minsize=100)
            else:
                self.entry_frame.grid_columnconfigure(col, weight=0)

        # Notiz-Zeile: eine kurze Notiz je Projekt/Tag (max. 44 Wörter). Wird
        # automatisch zum gewählten Datum + Projekt geladen/gespeichert und in
        # der Wochenansicht beim Hovern angezeigt.
        self.note_label = Label(self.entry_frame, text="Notiz:", **label_config)
        self.note_label.grid(row=2, column=0, pady=(0, 4), padx=3, sticky="nw")
        # Mitwachsendes Notizfeld: 1 Zeile, wächst mit dem Inhalt bis zur
        # Einstellung "note_field_max_lines" (danach scrollt es). Enter
        # speichert; Shift+Enter fügt einen echten Zeilenumbruch ein
        # (clamp_note erhält Umbrüche, max. 6 Zeilen); Esc verwirft.
        self.note_entry = Text(
            self.entry_frame, height=1, wrap="word", relief="sunken", borderwidth=2, undo=True, **entry_config
        )
        self.note_entry.grid(row=2, column=1, columnspan=3, pady=(0, 4), padx=3, sticky="ew")
        self.note_entry.bind("<Return>", self._on_note_return)
        # Spezifischeres Binding gewinnt in Tk automatisch vor <Return>.
        self.note_entry.bind("<Shift-Return>", self._on_note_shift_return)
        self.note_entry.bind("<FocusOut>", self._on_note_changed)
        self.note_entry.bind("<Escape>", self._on_note_escape)
        self.note_entry.bind("<Button-3>", self._show_note_menu)
        # Breitenänderung (Fenster ziehen) ändert den Umbruch → Höhe neu messen.
        self.note_entry.bind("<Configure>", lambda _e: self._autosize_note_entry(), add="+")
        # Explizite Wort-Navigation (Strg+Pfeil/BackSpace/Delete/A) im Notizfeld.
        bind_word_navigation(self.note_entry)
        _ToolTip(
            self.note_entry,
            "Notiz für dieses Datum + Projekt (max. 44 Wörter) · Enter: speichern · Esc: verwerfen"
            " · Shift+Enter: Zeilenumbruch · Rechtsklick: frühere Notizen",
        )
        # Platzhalter als Overlay-Label ÜBER dem Feld — bewusst KEIN Text im
        # Widget-Inhalt (der würde mit _flush_pending_note/clamp_note kollidieren).
        self._note_placeholder = Label(
            self.entry_frame,
            text="Notiz... (Rechtsklick: frühere Notizen)",
            bg="#FFFFFF",
            fg="#909090",
            font=("MS Sans Serif", 10),
        )
        self._note_placeholder.bind("<Button-1>", lambda _e: self.note_entry.focus_set())
        self._note_placeholder.bind("<Button-3>", self._show_note_menu)
        self.note_entry.bind("<KeyRelease>", lambda _e: self._on_note_typing(), add="+")
        # Mittelklick-Paste (X11 PRIMARY-Selection) ändert den Text ohne
        # KeyRelease — das Klassenbinding insertet erst NACH dem Widget-
        # Binding, daher via after_idle prüfen, sonst bliebe das Overlay stehen.
        self.note_entry.bind("<ButtonRelease-2>", lambda _e: self.note_entry.after_idle(self._on_note_typing), add="+")
        self._update_note_placeholder()
        # Rechte Spalte der Notiz-Zeile: Übertragen-Häkchen + Wortzähler
        # (Zähler erscheint erst kurz vor dem Limit — weiches Limit statt
        # stillem Abschneiden).
        note_side = Frame(self.entry_frame, bg="#C0C0C0")
        note_side.grid(row=2, column=4, pady=(0, 4), padx=3, sticky="nw")
        # Übertragen-Status: markiert, dass diese Zeit (Projekt+Tag) bereits
        # manuell ins Firmensystem eingetragen wurde. Setzt beim Anhaken das
        # heutige Datum als Übertragungsdatum.
        self._transferred_var = BooleanVar(value=False)
        self.transferred_check = Checkbutton(
            note_side,
            text="übertragen",
            variable=self._transferred_var,
            command=self._on_transferred_toggled,
            bg="#C0C0C0",
            fg="black",
            selectcolor="#C0C0C0",
            activebackground="#C0C0C0",
            font=("MS Sans Serif", 9),
        )
        self.transferred_check.pack(anchor="w")
        _ToolTip(
            self.transferred_check,
            "Diese Zeit (Projekt + Tag) wurde manuell ins Firmensystem übertragen · Strg+G: togglen",
        )
        self._note_counter_label = Label(note_side, text="", bg="#C0C0C0", fg="#404040", font=("MS Sans Serif", 8))
        self._note_counter_label.pack(anchor="w", padx=2)
        # Merker für den zuletzt geladenen Notiz-Schlüssel + Text, damit ein
        # Flush ohne Änderung nicht unnötig speichert.
        self._note_loaded_key: tuple[str, str, str] | None = None
        self._note_loaded_text: str = ""

        # =====================================================
        # ROW 2: Timer / Wochenübersicht (umschaltbare Kachel)
        # =====================================================
        # Container mit fester Höhe für die Timer-Kachel.
        self.tile_container = Frame(self.frame, bg="#C0C0C0", height=140)
        self.tile_container.grid(row=2, column=0, columnspan=6, pady=5, padx=5, sticky="ew")
        self.tile_container.grid_propagate(False)
        self.tile_container.grid_rowconfigure(0, weight=1)
        self.tile_container.grid_columnconfigure(0, weight=1)

        self.timer_frame = Frame(self.tile_container, bg="#C0C0C0", border=2, relief="sunken", padx=5, pady=5)
        self.timer_frame.grid(row=0, column=0, sticky="nsew")

        # Leerlauf-Grau schon beim Start — identisch zu _set_timer_color("idle")
        # (früher rot bis zum ersten Stopp, danach grau).
        self.timer_time_label = Label(
            self.timer_frame, text="00:00:00", bg="#C0C0C0", fg="#666666", font=("MS Sans Serif", 28, "bold")
        )
        self.timer_time_label.grid(row=0, column=0, pady=5, padx=10, sticky="w")

        self.timer_subtitle_label = Label(
            self.timer_frame, text="", bg="#C0C0C0", fg="#666666", font=("MS Sans Serif", 12)
        )
        self.timer_subtitle_label.grid(row=0, column=1, pady=5, padx=10, sticky="w")

        # Pause timer — directly in timer_frame, right-aligned below the toggle button
        # Nur während einer Pause sichtbar (kein »--:--«-Platzhalter im Leerlauf).
        self.break_time_label = Label(
            self.timer_frame, text="", bg="#C0C0C0", fg="#0000FF", font=("MS Sans Serif", 12, "bold")
        )
        self.break_time_label.grid(row=0, column=2, pady=5, padx=10, sticky="e")
        _ToolTip(self.break_time_label, "Aktuelle Pause (Countdown oder Dauer)")

        # Row 1: Tag-/KW-Summe aller Projekte (Projekt-Gesamtzeit im Tooltip)
        self.timer_total_label = Label(self.timer_frame, text="", bg="#C0C0C0", fg="#404040", font=("MS Sans Serif", 9))
        self.timer_total_label.grid(row=1, column=0, columnspan=2, padx=12, pady=(0, 2), sticky="sw")
        self._timer_total_tip = _ToolTip(self.timer_total_label, "")

        self.break_total_label = Label(self.timer_frame, text="", bg="#C0C0C0", fg="#404040", font=("MS Sans Serif", 9))
        self.break_total_label.grid(row=1, column=2, padx=12, pady=(0, 2), sticky="se")
        self._break_total_tip = _ToolTip(self.break_total_label, "")

        self.timer_frame.grid_columnconfigure(0, weight=0)
        self.timer_frame.grid_columnconfigure(1, weight=1)
        self.timer_frame.grid_columnconfigure(2, weight=0)

        # Keep legacy reference for tests
        self.timer_label = self.timer_time_label

        # Wochen-Kachel wird erst nach db_content_frame gebaut (siehe unten).

        # Dezenter, kleiner Umschalt-Link — lebt per place() im tile_container,
        # ganz oben rechts (y=2, über dem Pausen-Bereich, klein und unscheinbar).
        self.toggle_view_button = Button(
            self.tile_container,
            text="Woche ›",
            command=self._show_week_view,
            bg="#C0C0C0",
            fg="#666666",
            font=("MS Sans Serif", 8),
            relief="flat",
            borderwidth=0,
            padx=0,
            pady=0,
            cursor="hand2",
        )
        self.toggle_view_button.place(relx=1.0, y=4, anchor="ne", x=-9)
        self.toggle_view_button.lift()
        # Kachelhöhe aus dem Inhalt ableiten statt fix 140 px: die feste Höhe
        # ließ unter dem Σ-/Pausen-Zeile einen leeren Streifen, der der
        # Tagesliste fehlte. Font-Metriken (Windows vs. Linux) sind so mit
        # abgedeckt; +16 px Luft für den Umschalt-Link oben rechts.
        self.timer_frame.update_idletasks()
        self.tile_container.configure(height=max(90, self.timer_frame.winfo_reqheight() + 16))

        # =====================================================
        # ROW 3: Database content listbox
        # =====================================================
        self.db_content_frame = Frame(self.frame, bg="#C0C0C0")
        self.db_content_frame.grid(row=3, column=0, columnspan=6, pady=5, padx=5, sticky="nsew")

        # Tagesliste — Aufbau, Rendering und Kontextmenü leben in
        # day_list.DayListView; die App exponiert Delegates (siehe unten).
        self.day_list_view = DayListView(self, self.db_content_frame)

        # Wochen-Kachel — überlagert die Listbox, nicht den Timer.
        self._build_week_frame()

        # =====================================================
        # ROW 4: Console + Clear button
        # =====================================================
        self.console_frame = Frame(self.frame, bg="#C0C0C0")
        self.console_frame.grid(row=4, column=0, columnspan=6, sticky="nsew")

        # Toolbar: Einklapp-Toggle links, Leeren/Kopieren rechts.
        self.console_toolbar = Frame(self.console_frame, bg="#C0C0C0")
        self.console_toolbar.grid(row=0, column=0, columnspan=2, sticky="ew")
        self._console_collapsed = bool(self.config.get("console_collapsed", False))
        self.console_toggle_button = Button(
            self.console_toolbar,
            text="▾ Konsole",
            command=self._toggle_console_collapsed,
            bg="#C0C0C0",
            fg="#666666",
            font=("MS Sans Serif", 8),
            relief="flat",
            borderwidth=0,
            cursor="hand2",
        )
        self.console_toggle_button.pack(side="left", padx=2, pady=1)
        _ToolTip(self.console_toggle_button, "Konsole ein-/ausklappen")
        self.clear_button = Button(
            self.console_toolbar,
            text="Konsole leeren",
            command=self.clear_console,
            bg="#D4D0C8",
            fg="black",
            font=("MS Sans Serif", 8),
            relief="raised",
            borderwidth=1,
        )
        self.clear_button.pack(side="right", padx=2, pady=1)
        self.copy_console_button = Button(
            self.console_toolbar,
            text="Kopieren",
            command=self._copy_console,
            bg="#D4D0C8",
            fg="black",
            font=("MS Sans Serif", 8),
            relief="raised",
            borderwidth=1,
        )
        self.copy_console_button.pack(side="right", padx=2, pady=1)

        self.console = Text(
            self.console_frame, wrap="word", state="disabled", height=8, bg="black", fg="white", font=("Courier", 10)
        )
        self.console.grid(row=1, column=0, sticky="nsew")

        self.scrollbar = Scrollbar(
            self.console_frame, orient=VERTICAL, command=self.console.yview, bg="#C0C0C0", width=16
        )
        self.scrollbar.grid(row=1, column=1, sticky="ns")
        self.console["yscrollcommand"] = self.scrollbar.set

        # =====================================================
        # ROW 5: Status bar
        # =====================================================
        self._status_frame = Frame(self.frame, bg="#C0C0C0", height=20, relief="sunken", borderwidth=1)
        self._status_frame.grid(row=5, column=0, columnspan=6, sticky="ew", padx=5, pady=(2, 0))
        self._status_frame.grid_propagate(False)

        self._status_date_label = Label(
            self._status_frame, text="", bg="#C0C0C0", fg="#333333", font=("MS Sans Serif", 8), anchor="w"
        )
        self._status_date_label.pack(side="left", padx=4)

        # Nur der Punkt — das frühere "aktuell/veraltet"-Textlabel trug keine
        # Information, die der Punkt + Tooltip nicht auch liefert (Zustand
        # heilt sich binnen 2 s selbst). VOR dem Fehler-Label packen: pack
        # quetscht bei Platznot die zuletzt gepackten Widgets zuerst — eine
        # lange Fehlermeldung darf die Sync-Ampel nie verdrängen.
        self._sync_canvas = Canvas(self._status_frame, width=14, height=14, bg="#C0C0C0", highlightthickness=0)
        self._sync_canvas.pack(side="right", padx=2)
        self._sync_dot = self._sync_canvas.create_oval(2, 2, 12, 12, fill="#00AA00", outline="#006600")
        _ToolTip(self._sync_canvas, "Sync-Status: grün = aktuell, gelb = Daten veraltet · F5 = neu laden")

        # Fehler zusätzlich rot in der Statusleiste — die Konsole kann
        # eingeklappt oder weggescrollt sein, die Statusleiste ist immer
        # sichtbar (Meldung heilt sich selbst, siehe _flag_error_feedback).
        # Als LETZTES gepackt: bei schmalem Fenster wird der Fehlertext
        # geclippt, Datum und Sync-Punkt bleiben stehen.
        self._status_error_label = Label(
            self._status_frame, text="", bg="#C0C0C0", fg="red", font=("MS Sans Serif", 8), anchor="w"
        )
        self._status_error_label.pack(side="left", padx=8)
        self._status_error_after_id = None
        # Info-Meldung + optionaler „Rückgängig"-Link (Undo statt Rückfrage).
        # Teilt sich den Platz mit dem Fehler-Label; beide räumen sich selbst.
        self._status_info_label = Label(
            self._status_frame, text="", bg="#C0C0C0", fg="black", font=("MS Sans Serif", 8), anchor="w"
        )
        self._status_info_label.pack(side="left", padx=(8, 2))
        self._status_undo_link = Label(
            self._status_frame,
            text="",
            bg="#C0C0C0",
            fg="#0000CC",
            font=("MS Sans Serif", 8, "underline"),
            cursor="hand2",
        )
        self._status_undo_link.pack(side="left")
        self._status_undo_link.bind("<Button-1>", lambda _e: self._on_status_link())

        # =====================================================
        # Grid weights
        # =====================================================
        # Tagesliste (Zeile 3) wächst 3:1 gegenüber der Konsole (Zeile 4) —
        # bei 1:1 fräße die Konsole beim Vergrößern die halbe Fensterhöhe.
        self.frame.grid_rowconfigure(3, weight=3)
        self.frame.grid_rowconfigure(4, weight=1)
        # Alle Kinder spannen columnspan=6 — eine 7. Spalte gäbe nur toten Rand.
        for col in range(6):
            self.frame.grid_columnconfigure(col, weight=1)
        self.console_frame.grid_rowconfigure(1, weight=1)
        self.console_frame.grid_columnconfigure(0, weight=1)
        self.db_content_frame.grid_rowconfigure(0, weight=1)
        self.db_content_frame.grid_columnconfigure(0, weight=1)

        # Gespeicherten Einklapp-Zustand der Konsole anwenden.
        self._apply_console_collapsed()

        # Redirect stdout and stderr to the console
        sys.stdout = self
        sys.stderr = self

        # Mini mode widgets are created lazily on first toggle.
        self._mini_toplevel = None
        self._mini_frame = None
        self._mini_start_btn = None
        self._mini_pause_btn = None
        self._mini_stop_btn = None
        self._mini_restore_btn = None
        self._mini_timer_label = None
        self._mini_break_label = None
        self._mini_project_combo = None

        # Database connection
        try:
            # create_connection legt eine fehlende DB-Datei kommentarlos neu an
            # (inkl. Verzeichnis). Beim App-Start wäre das fatal: Liegt die
            # konfigurierte DB z. B. auf einem nicht gemounteten Laufwerk,
            # liefe das Tracking still in eine leere Datenbank. Daher sichtbar
            # warnen und erst nach Bestätigung neu anlegen.
            if not os.path.exists(self._db_path):
                self.write(f"Konfigurierte Datenbank nicht gefunden: {self._db_path}", error=True)
                if self._confirm_create_missing_db(self._db_path):
                    self.write(f"Neue Datenbank wird angelegt: {self._db_path}")
                    self.db_conn = create_connection(self._db_path)
                else:
                    self.write(
                        "Start ohne Datenbank — Pfad prüfen (Laufwerk eingebunden?) und in den "
                        "Einstellungen die Datenbank laden.",
                        error=True,
                    )
                    self.db_conn = None
            else:
                self.db_conn = create_connection(self._db_path)
            if self.db_conn:
                logger.info("Datenbankverbindung hergestellt: %s", self._db_path)
                create_main_table(self.db_conn)
                create_events_table(self.db_conn)
                create_break_events_table(self.db_conn)
                close_stale_breaks(self.db_conn)
                # Heartbeat VOR dem Aufräumen lesen — close_stale_sessions
                # verbraucht ihn; für die Konsolen-Meldung wird er gebraucht.
                last_seen = read_heartbeat(self.db_conn)
                stale_count = close_stale_sessions(self.db_conn)
                if stale_count:
                    logger.info("Bereinigt: %d verwaiste Session(s) geschlossen.", stale_count)
                self._report_stale_sessions(stale_count, last_seen)
                migrate_legacy_user_tables(self.db_conn)
                migrate_projects_to_table(self.db_conn)
                migrate_repair_dates(self.db_conn)
                # Tägliches Backup NACH den Migrationen: gesichert wird der
                # bereits migrierte Stand (ein Restore trifft das aktuelle
                # Schema). Ein Fehlschlag warnt nur — die App startet trotzdem.
                if (
                    backup_database_daily(
                        self.db_conn,
                        self._db_path,
                        keep=int(self.config.get("backup_keep", 7)),
                        backup_dir=self.backup_dir(),
                    )
                    is None
                ):
                    self.write("Tägliches Datenbank-Backup fehlgeschlagen — Details im Log.", error=True)
                self._select_defaults()
                self.update_db_content()
                self._load_note()
        except Exception as e:
            logger.exception("Datenbankverbindung fehlgeschlagen: %s", e)
            self.write(f"Datenbankverbindung fehlgeschlagen: {e}", error=True)
            self.db_conn = None

        self.session_active = {}
        self.timer_running = False
        self.timer_start_time = None
        self.update_timer_realtime()

        # Keyboard shortcuts
        # bind_all statt bind: die Shortcuts sollen auch im Mini-Modus-Toplevel
        # funktionieren (bind auf master greift dort nicht).
        # Strg+S/E/P/M über _shortcut_guard: die Tk-Emacs-Bindings (Strg+E =
        # Zeilenende, Strg+P = Zeile hoch) gehören in Textfeldern dem Widget —
        # sonst stoppt/pausiert Tippen im Notizfeld still die Session. Strg+M
        # ebenfalls: mitten im Tippen dürfte das Hauptfenster (samt Notizfeld)
        # nicht in den Mini-Modus verschwinden.
        master.bind_all("<Control-s>", lambda e: self._shortcut_guard(e, self.start_session))
        master.bind_all("<Control-e>", lambda e: self._shortcut_guard(e, self.stop_session))
        master.bind_all("<Control-m>", lambda e: self._shortcut_guard(e, self._toggle_mini_mode))
        master.bind_all("<Control-p>", lambda e: self._shortcut_guard(e, self.pause_session))
        # F5 ersetzt den früheren ⟳-Button (Anzeige aus der DB neu laden).
        master.bind_all("<F5>", lambda e: self.update_duration())
        # Datums-Navigation ohne Maus: Strg+←/→ = Tag zurück/vor, Strg+T = heute.
        # Über _shortcut_guard, damit die Standard-Textnavigation (Wortsprung,
        # Zeichen-Tausch) in Eingabefeldern nicht gekapert wird.
        master.bind_all("<Control-Left>", lambda e: self._shortcut_guard(e, lambda: self._step_date(-1)))
        master.bind_all("<Control-Right>", lambda e: self._shortcut_guard(e, lambda: self._step_date(1)))
        master.bind_all("<Control-t>", lambda e: self._shortcut_guard(e, self.set_today_date))
        # Abgleich-Workflow ohne Maus: Strg+G = übertragen-Häkchen togglen,
        # Strg+N = Notizfeld fokussieren. Beide über _shortcut_guard: in
        # Textfeldern gehören die Tasten dem Widget (Strg+N = Zeile runter
        # in den Tk-Emacs-Bindings).
        master.bind_all("<Control-g>", lambda e: self._shortcut_guard(e, self._toggle_transferred_shortcut))
        master.bind_all("<Control-n>", lambda e: self._shortcut_guard(e, self._focus_note_entry))
        # Strg+Umschalt+N = Zeit nachtragen (Dialog), Strg+Z = letzte Lösch-/
        # Änderungsaktion rückgängig. Beide geguardet: in Textfeldern gehört
        # Strg+Z dem Widget (Notizfeld hat eigenes Undo).
        master.bind_all("<Control-N>", lambda e: self._shortcut_guard(e, self.add_manual_event))
        master.bind_all("<Control-z>", lambda e: self._shortcut_guard(e, self._undo_last))
        # Strg+U = Übertragen-Ansicht; Strg+1..9 = Projekt Nr. 1..9 der Liste
        # (Toggl/Timing-Muster: Projektwechsel ohne Maus, auch während der
        # Timer läuft — dann wie ein Wechsel per Auswahl).
        master.bind_all("<Control-u>", lambda e: self._shortcut_guard(e, self.open_transfer_view))
        for _n in range(1, 10):
            master.bind_all(
                f"<Control-Key-{_n}>", lambda e, n=_n: self._shortcut_guard(e, lambda: self._quick_select_project(n))
            )

        # Session protection: ask before closing with active session
        master.protocol("WM_DELETE_WINDOW", self._on_closing)
        self._install_session_end_handler()

        # "+"-Button-Sichtbarkeit initial setzen: das Datumsfeld startet mit
        # heute — ohne diesen Aufruf bliebe der Button (grid_remove beim
        # Aufbau) bis zur ersten Datumsfeld-Interaktion versteckt.
        self._update_add_event_button_visibility()

        # Pre-resolve sound path and player executable for instant playback.
        self._preload_sound()

    def _shortcut_guard(self, event, action) -> str | None:
        """Führt einen globalen Shortcut nur aus, wenn kein Textfeld fokussiert ist.

        ``bind_all`` feuert VOR den Klassen-Bindings der Widgets; Strg+←/→
        (Wortsprung) und Strg+T (Zeichen-Tausch) sind aber Standard-Editier-
        Tasten in Entry/Text/Combobox — dort gehört die Taste dem Widget.

        Bei aktivem modalem Grab (Einstellungen, Session-Editor, …) feuern
        globale Shortcuts ebenfalls nicht: der Dialog besitzt die Tastatur
        exklusiv, Hauptfenster-Aktionen wären dort unsichtbare Nebenwirkungen.
        """
        widget = event.widget
        try:
            # readonly-Combobox (Projekt/Benutzer) ist eine reine Auswahlliste
            # ohne Textbearbeitung — dort gelten die Shortcuts.
            if (
                widget is not None
                and widget.winfo_class() in ("Entry", "TEntry", "Text", "TCombobox", "Spinbox")
                and not (widget.winfo_class() == "TCombobox" and widget.instate(["readonly"]))
            ):
                return None
            if self.master.grab_current() is not None:
                return None
        except Exception:  # noqa: BLE001 — Widget kann bereits zerstört sein
            return None
        action()
        return "break"

    # ----- Übertragen, KI, Projekt-Schnellwahl, Erinnerungen -----
    def backup_dir(self, default_only: bool = False) -> str:
        """Ordner der Tages-Backups (Einstellung oder ``<DB-Ordner>/backups``)."""
        custom = "" if default_only else str(self.config.get("backup_dir") or "").strip()
        db_path = getattr(self, "_db_path", "") or DATABASE_PATH
        return custom or os.path.join(os.path.dirname(os.path.abspath(db_path)), "backups")

    def _startup_project(self) -> str:
        """Projekt für Start/DB-Wechsel: festes Standard-Projekt, sonst das
        zuletzt genutzte — jeweils nur, wenn es in der DB sichtbar existiert —,
        sonst das erste der Liste; "1" nur für eine projektlose Datenbank."""
        projects = get_all_projects(self.db_conn) if self.db_conn else []
        for key in ("default_project", "last_project"):
            name = str(self.config.get(key) or "").strip()
            if name and name in projects:
                return name
        return projects[0] if projects else "1"

    def _startup_user(self) -> str:
        """Benutzer für Start/DB-Wechsel: Standard-Benutzer, wenn er sichtbar
        existiert, sonst der erste aktive; nur ohne aktive Benutzer der
        Standard-Name selbst (wird dann angelegt)."""
        users = get_all_users(self.db_conn) if self.db_conn else []
        default_user = str(self.config.get("default_user") or "").strip()
        if default_user and default_user in users:
            return default_user
        if users:
            if default_user:
                logger.info("Standard-Benutzer '%s' nicht verfügbar — verwende '%s'.", default_user, users[0])
            return users[0]
        return default_user or "Benutzer"

    def _select_defaults(self) -> None:
        """Benutzer + Projekt auf die Standardwerte stellen (Start, DB-Wechsel,
        geänderte Standards). Wählt nur Bestehendes — angelegt wird einzig
        bei einer Datenbank ohne (aktive) Benutzer bzw. Projekte."""
        if not self.db_conn:
            return
        user = self._startup_user()
        project = self._startup_project()
        if user not in get_all_users(self.db_conn, include_archived=True):
            check_user(self.db_conn, user)
        if project not in get_all_projects(self.db_conn, include_archived=True):
            check_project(self.db_conn, project)
        self._refresh_comboboxes(force=True)
        self.name_entry.set(user)
        self._set_project(project)

    def _remember_last_project(self, project: str) -> None:
        if project and self.config.get("last_project") != project:
            self.config["last_project"] = project
            self._save_config_safe(self.config)

    def _quick_select_project(self, n: int) -> None:
        """Strg+1..9: n-tes Projekt der Auswahlliste wählen (bei laufendem
        Timer = Projektwechsel wie per Auswahl)."""
        if self._break_active:
            self._flash_status("Während einer Pause kein Projektwechsel.", ms=4000)
            return
        values = list(self._cached_projects)
        if not 1 <= n <= len(values):
            self._flash_status(f"Kein Projekt Nr. {n} in der Liste.", ms=4000)
            return
        if self._mini_mode:
            self._mini_project_combo.set(values[n - 1])
            self._on_mini_project_selected()
        else:
            self.project_entry.set(values[n - 1])
            self._on_project_selected()

    def _selected_day(self):
        d = parse_ui_date(self.date_entry.get()) or datetime.now().date()
        return min(d, datetime.now().date())

    def open_transfer_view(self, day=None) -> None:
        """Strg+U: Übertragen-Ansicht (ein Fenster, wird wiederverwendet)."""
        if not self.db_conn:
            self._warn_no_database()
            return
        self._flush_pending_note()
        day = day or self._selected_day()
        dlg = self._transfer_dialog
        if dlg is not None and dlg.win.winfo_exists():
            dlg.day = day
            dlg.render()
            dlg.win.deiconify()
            dlg.win.lift()
            return
        self._transfer_dialog = TransferDialog(self, day)

    def _after_transfer_change(self) -> None:
        """Nach Übertragen-/Notiz-Änderung aus Nebenfenstern alles nachziehen."""
        self.update_db_content()
        self._load_note()
        if self._week_view_active:
            self._refresh_week_view()

    def _apply_ai_note(self, project: str, day, text: str, conn=None) -> None:
        """KI-Buchungstext als Notiz speichern — mit Rückgängig (alte Stichpunkte).

        ``conn``: Verbindung beim Öffnen des KI-Dialogs; wurde seitdem die
        Datenbank gewechselt, wird nichts geschrieben."""
        name = self._get_name_silent()
        if not name or not self.db_conn:
            return
        if conn is not None and conn is not self.db_conn:
            self.write("Datenbank wurde gewechselt — Buchungstext nicht übernommen.", error=True)
            return
        self._flush_pending_note()
        iso = day.strftime(DATE_FORMAT)
        conn = self.db_conn
        old = get_daily_meta(conn, name, project, iso).get("note", "")
        set_daily_note(conn, name, project, iso, clamp_note(text))
        self._after_transfer_change()
        if self._transfer_dialog is not None and self._transfer_dialog.win.winfo_exists():
            self._transfer_dialog.render()
        self._flash_status(
            f"Buchungstext für »{project}« übernommen.",
            undo=lambda: set_daily_note(conn, name, project, iso, old),
        )

    def open_ai_dialog(self, project: str | None = None, day=None) -> None:
        """KI-Buchungstext für Projekt/Tag (Standard: Auswahl im Hauptfenster)."""
        if not self.db_conn:
            self._warn_no_database()
            return
        self._flush_pending_note()
        project = project or self._get_project_silent()
        name = self._get_name_silent()
        if not project or not name:
            self.write("Bitte Benutzer und Projekt wählen.", error=True)
            return
        day = day or self._selected_day()
        note = get_daily_meta(self.db_conn, name, project, day.strftime(DATE_FORMAT)).get("note", "")
        dur = next((r["time"] for r in transfer_rows(self, day) if r["project"] == project), "")
        conn = self.db_conn
        AiTextDialog(self, project, note, dur, lambda text: self._apply_ai_note(project, day, text, conn=conn))

    def open_forecast_view(self) -> None:
        """Extras › Wochenprognose (ein Fenster, wird wiederverwendet)."""
        from forecast_view import ForecastDialog  # noqa: PLC0415 — erst bei Bedarf laden

        if not self.db_conn:
            self._warn_no_database()
            return
        dlg = getattr(self, "_forecast_dialog", None)
        if dlg is not None and dlg.win.winfo_exists():
            dlg.render()
            dlg.win.deiconify()
            dlg.win.lift()
            return
        self._forecast_dialog = ForecastDialog(self)

    def open_absence_dialog(self, day=None) -> None:
        """Sitzung › Abwesenheit eintragen (auch per Rechtsklick in Woche/Monat/Liste)."""
        from absence_dialog import AbsenceDialog  # noqa: PLC0415 — erst bei Bedarf laden

        if not self.db_conn:
            self._warn_no_database()
            return
        if not self._get_name_silent():
            self.write("Bitte Benutzer wählen.", error=True)
            return
        day = day or parse_ui_date(self.date_entry.get()) or datetime.now().date()
        AbsenceDialog(self, day)

    def _after_absence_change(self) -> None:
        """Nach Eintragen/Entfernen einer Abwesenheit Woche/Monat/Kachel nachziehen."""
        self._force_date_refresh()

    def _sync_ai_menu(self) -> None:
        """KI-Menüeintrag nur bei eingeschaltetem Assistenten aktiv."""
        state = "normal" if self.config.get("ai_enabled") else "disabled"
        with contextlib.suppress(Exception):
            self._extras_menu.entryconfig(self._ai_menu_index, state=state)

    def _notify(self, message: str, ms: int = 60000, action=None) -> None:
        """Hinweis in Konsole + Statusleiste, ohne ein offenes Rückgängig zu verdrängen;
        blinkt zusätzlich in der Taskleiste (Windows), falls das Fenster im Hintergrund ist.

        ``action``: optional ``(Linktext, Callable)`` — erscheint als Link hinter
        dem Hinweis (z. B. »Ansehen«).
        """
        if self._undo_action is None:
            self._flash_status(message, ms=ms, action=action)
        else:
            self.write(message)
        if sys.platform.startswith("win"):
            with contextlib.suppress(Exception):
                import ctypes  # noqa: PLC0415
                from ctypes import wintypes  # noqa: PLC0415

                class FlashInfo(ctypes.Structure):
                    _fields_ = [
                        ("cbSize", wintypes.UINT),
                        ("hwnd", wintypes.HWND),
                        ("dwFlags", wintypes.DWORD),
                        ("uCount", wintypes.UINT),
                        ("dwTimeout", wintypes.DWORD),
                    ]

                win = self._mini_toplevel if self._mini_mode and getattr(self, "_mini_toplevel", None) else self.master
                user32 = ctypes.windll.user32
                user32.GetParent.argtypes = [wintypes.HWND]
                user32.GetParent.restype = wintypes.HWND
                user32.FlashWindowEx.argtypes = [ctypes.POINTER(FlashInfo)]
                hwnd = user32.GetParent(win.winfo_id())
                # FLASHW_TRAY | FLASHW_TIMERNOFG: Taskleiste blinkt, bis das Fenster vorn ist.
                info = FlashInfo(ctypes.sizeof(FlashInfo), hwnd, 0x2 | 0xC, 0, 0)
                user32.FlashWindowEx(ctypes.byref(info))

    def _maybe_remind(self) -> None:
        """Höchstens einmal pro Minute: sanfte Erinnerungen prüfen."""
        now = time.time()
        if self.timer_running or self._break_active:
            self._timer_seen_running_ts = now
        if now - self._reminder_checked_ts < 60:
            return
        self._reminder_checked_ts = now
        try:
            self._remind_no_timer()
            self._remind_transfer()
            self._remind_missing_days()
        except Exception:  # noqa: BLE001 — Erinnerungen dürfen den Tick nie reißen
            logger.exception("Erinnerungs-Prüfung fehlgeschlagen")

    def _remind_no_timer(self) -> None:
        """»Arbeitszeit, aber kein Timer läuft« — nur wenn der Nutzer am PC aktiv
        ist, im Zeitfenster eines Soll-Arbeitstags, seit ≥ 10 min ohne Timer und
        höchstens alle 30 min. Ganztägige Abwesenheit (Urlaub/Krank/Frei) →
        keine Erinnerung; ein halber Urlaubstag halbiert das Soll."""
        cfg = self.config
        if not cfg.get("remind_no_timer") or self.timer_running or self._break_active or not self.db_conn:
            return
        window = parse_time_range(str(cfg.get("remind_window", "")))
        if window is None:
            return
        now = datetime.now()
        (sh, sm), (eh, em) = window
        if not (sh * 60 + sm <= now.hour * 60 + now.minute < eh * 60 + em):
            return
        target = target_hours_for(now.date(), cfg)
        if target <= 0:
            return
        t = time.time()
        if t - self._timer_seen_running_ts < 10 * 60 or t - self._last_no_timer_reminder < 30 * 60:
            return
        idle = get_idle_seconds()
        if idle is not None and idle > 120:
            return  # nicht am Rechner (Meeting, Pause) — dann nicht nerven
        name = self._get_name_silent()
        if name:
            absence = get_absences_for_range(self.db_conn, name, now.date(), now.date()).get(
                now.date().strftime(DATE_FORMAT)
            )
            if absence and float(absence[1]) >= 1.0:
                return  # ganzer Tag Urlaub/Krank/Frei — keine Erinnerung
            target = effective_day_target(now.date(), cfg, absence)
            today = compute_last_n_days_hours_by_project(self.db_conn, name, n=1, end_date=now.date())
            if today and sum(today[0][1].values()) >= target:
                return  # Soll erreicht
        self._last_no_timer_reminder = t
        project = self._get_project_silent()
        hint = f" — Strg+S startet »{project}«" if project else ""
        self._notify(f"Kein Timer läuft{hint}.")

    def _remind_transfer(self) -> None:
        """Nach Ende des Erinnerungs-Zeitfensters einmal täglich: offene
        Übertragungen von heute (freitags: der ganzen Woche) melden."""
        cfg = self.config
        name = self._get_name_silent()
        if not cfg.get("remind_transfer") or not self.db_conn or not name or self.timer_running:
            return
        now = datetime.now()
        today = now.date()
        if self._transfer_reminded_on == today:
            return
        window = parse_time_range(str(cfg.get("remind_window", ""))) or ((8, 0), (17, 0))
        eh, em = window[1]
        if now.hour * 60 + now.minute < eh * 60 + em:
            return
        n_days = today.weekday() + 1 if today.weekday() == 4 else 1
        data = compute_last_n_days_hours_by_project(self.db_conn, name, n=n_days, end_date=today)
        meta = get_daily_meta_for_range(self.db_conn, name, [iso for iso, _ in data])
        open_items = [
            (p, iso)
            for iso, hrs in data
            for p, h in hrs.items()
            if round(h * 60) > 0 and not meta.get((p, iso), {}).get("transferred")
        ]
        if open_items:
            # Erst merken, wenn wirklich erinnert wurde — sonst verbrauchte ein
            # App-Start nach Feierabend ohne offene Einträge die Tageserinnerung.
            self._transfer_reminded_on = today
            scope = "diese Woche" if n_days > 1 else "heute"
            noun = "Eintrag" if len(open_items) == 1 else "Einträge"
            self._notify(f"{len(open_items)} {noun} {scope} noch nicht übertragen — Strg+U öffnet die Übersicht.")

    def _remind_missing_days(self) -> None:
        """Einmal täglich: vergangene Arbeitstage ohne Eintrag und ohne Abwesenheit.

        Ein Arbeitstag mit 0 h gilt als vergessen (Abwesenheiten werden
        ausdrücklich eingetragen). Geprüft werden die laufende und die vorige
        ISO-Woche bis gestern — so fällt montags auch der vergessene Freitag
        auf. Liegt der Tag mitten in der Woche (davor UND danach gearbeitet),
        ist »vergessen« fast sicher; das sagt die Meldung dann auch so.
        """
        cfg = self.config
        name = self._get_name_silent()
        if not cfg.get("remind_missing", True) or not self.db_conn or not name:
            return
        today = date.today()
        # Pro Tag, Benutzer und Datenbank einmal — ein Wechsel prüft neu.
        key = (today, name, id(self.db_conn))
        if self._missing_reminded_on == key:
            return
        start = today - timedelta(days=today.weekday() + 7)  # Montag der Vorwoche
        n_days = (today - start).days + 1
        data = compute_last_n_days_hours_by_project(self.db_conn, name, n=n_days, end_date=today)
        hours = {iso: sum(h.values()) for iso, h in data}
        absences = get_absences_for_range(self.db_conn, name, start, today)
        first_day = get_first_event_date(self.db_conn, name)
        missing = missing_workdays(hours, absences, cfg, start, today, first_day)
        # Erst merken, wenn geprüft werden konnte — auch »nichts fehlt« gilt
        # für den ganzen Tag (Nachtragen beseitigt die Meldung ohnehin).
        self._missing_reminded_on = key
        if not missing:
            return
        first = missing[0][0]

        def _label(d) -> str:
            return f"{_WEEKDAYS_DE[d.weekday()]} {d:%d.%m.}"

        if len(missing) == 1:
            if missing[0][1]:
                message = f"Kein Eintrag am {_label(first)} - wohl vergessen?"
            else:
                message = f"Kein Eintrag am {_label(first)} - vergessen oder abwesend?"
            action = ("Ansehen", lambda: self._show_missing_day(first, month=False))
        else:
            mid = sum(1 for _d, m in missing if m)
            message = f"{len(missing)} Arbeitstage ohne Eintrag, zuerst {_label(first)}"
            if mid:
                message += " - wohl vergessen?"
            action = ("Im Monat zeigen", lambda: self._show_missing_day(first, month=True))
        self._notify(message, action=action)
        self.write(
            "Ohne Eintrag: "
            + ", ".join(_label(d) + (" (mitten in der Woche)" if m else "") for d, m in missing)
            + " - Zeit nachtragen (Strg+Umschalt+N) oder Abwesenheit eintragen (Rechtsklick auf den Tag)."
        )

    def _show_missing_day(self, d, month: bool) -> None:
        """Statusleisten-Link: Tag ohne Eintrag zeigen (Tagesliste bzw. Monat)."""
        self.set_view_date(d)
        if month:
            self._show_month_view()
        else:
            self._show_day_view()

    def _on_status_link(self) -> None:
        """Klick auf den Statusleisten-Link: Rückgängig hat Vorrang, sonst die Aktion."""
        if self._undo_action is not None:
            self._undo_last()
            return
        action = self._status_action
        if action is None:
            return
        self._clear_status_info()
        try:
            action[1]()
        except Exception:  # noqa: BLE001 — ein Hinweis-Link darf die App nie reißen
            logger.exception("Statusleisten-Aktion fehlgeschlagen: %s", action[0])

    def _toggle_transferred_shortcut(self) -> None:
        """Strg+G: »übertragen«-Häkchen togglen — identisch zum Checkbox-Klick.

        ``invoke()`` toggelt die Variable und ruft das Checkbox-Kommando
        (``_on_transferred_toggled``); im disabled-Zustand (kein Benutzer/
        Projekt/Datum geladen) tut es — wie ein Klick — nichts.
        """
        if getattr(self, "transferred_check", None):
            self.transferred_check.invoke()

    def _focus_note_entry(self) -> None:
        """Strg+N: Fokus ins Notizfeld, Cursor ans Textende."""
        if getattr(self, "note_entry", None):
            self.note_entry.focus_set()
            self.note_entry.mark_set("insert", "end-1c")

    def _on_dialog_return(self, event, default_action) -> str:
        """Return in einem Dialog: fokussierter Button gewinnt, sonst Speichern.

        Windows-Konvention: Wer mit Tab auf „Abbrechen"/„Löschen" navigiert
        und Enter drückt, erwartet DIESEN Button — nicht das Standard-Kommando
        des Dialogs. Ohne diese Weiche speicherte Return auch bei Fokus auf
        Abbrechen.
        """
        w = event.widget
        try:
            if w is not None and w.winfo_class() == "Button":
                w.invoke()
                return "break"
        except Exception:  # noqa: BLE001 — Widget kann bereits zerstört sein
            pass
        default_action()
        return "break"

    def _fit_and_center(self, win, min_w: int = 0, min_h: int = 0, ref=None) -> None:
        """Passt einen Dialog an seinen Inhalt an und zentriert ihn über ``ref``.

        Ersetzt harte ``WxH``-Angaben: je nach Font-Metrik (MS Sans Serif fällt
        auf Linux auf eine andere Schrift zurück) schnitten fixe Größen sonst
        den unteren Rand ab — dieselbe Fehlerklasse, die im Einstellungs-Dialog
        bereits behoben wurde.

        WICHTIG: Erst aufrufen, NACHDEM der Dialog-Inhalt vollständig gebaut
        ist (misst sofort). Ein ``after_idle``-Aufruf vor dem Aufbau geht
        schief: ``wait_visibility()`` pumpt die Idle-Queue schon vor dem
        Inhalt leer — gemessen würde ein leerer Toplevel (200x200) und die
        explizite Geometrie friert diese Größe dauerhaft ein.

        Zeigt den (per ``withdraw()`` versteckt aufgebauten) Dialog danach
        modal an — siehe ``_show_modal``.
        """
        anchor = ref or self.master
        win.update_idletasks()
        width = max(min_w, win.winfo_reqwidth())
        height = max(min_h, win.winfo_reqheight())
        height = min(height, win.winfo_screenheight() - 80)
        x = anchor.winfo_x() + (anchor.winfo_width() - width) // 2
        y = max(0, anchor.winfo_y() + (anchor.winfo_height() - height) // 2)
        win.geometry(f"{width}x{height}+{x}+{y}")
        self._show_modal(win)

    @staticmethod
    def _show_modal(win) -> None:
        """Zeigt einen per ``withdraw()`` unsichtbar aufgebauten Dialog modal an.

        Die Dialoge werden direkt nach ``Toplevel(...)`` versteckt und erst
        hier — mit bereits gesetzter Geometrie — gemappt. Früher lief
        ``wait_visibility()`` vor dem Inhaltsaufbau: der leere Dialog war dann
        für einige Millisekunden oben links zu sehen, bevor er in die Mitte
        sprang. ``grab_set`` braucht ein sichtbares Fenster, daher erst nach
        ``wait_visibility``.
        """
        win.deiconify()
        win.wait_visibility()
        win.grab_set()

    def _build_menubar(self, master) -> None:
        """Native Menüleiste: Datei / Ansicht / Extras / Hilfe.

        Selten genutzte Aktionen (Auswertung, Einstellungen, DB-Wechsel, Über)
        wandern aus der Buttonzeile hierher — sichtbare Buttons bleiben nur die
        Primäraktionen Start/Pause/Stop/Mini.
        """
        menubar = Menu(master)

        file_menu = Menu(menubar, tearoff=0)
        file_menu.add_command(label="Neues Projekt...", command=self._add_project_dialog)
        file_menu.add_command(label="Neuer Benutzer...", command=self._add_user_dialog)
        file_menu.add_separator()
        file_menu.add_command(label="Datenbank laden...", command=self._menu_load_database)
        file_menu.add_separator()
        file_menu.add_command(label="Beenden", command=self._on_closing)
        menubar.add_cascade(label="Datei", menu=file_menu)

        # Sitzungs-Aktionen mit Accelerator-Anzeige: macht die Shortcuts
        # Strg+S/P/E sichtbar (die Buttons tragen keine Beschriftung dafür).
        session_menu = Menu(menubar, tearoff=0)
        session_menu.add_command(label="Start", accelerator="Strg+S", command=self.start_session)
        session_menu.add_command(label="Pause", accelerator="Strg+P", command=self.pause_session)
        session_menu.add_command(label="Stop", accelerator="Strg+E", command=self.stop_session)
        session_menu.add_separator()
        session_menu.add_command(
            label="Zeit nachtragen...", accelerator="Strg+Umschalt+N", command=self.add_manual_event
        )
        session_menu.add_command(label="Laufende Sitzung korrigieren...", command=self._adjust_running_session)
        session_menu.add_command(label="Übertragen...", accelerator="Strg+U", command=self.open_transfer_view)
        session_menu.add_command(label="Abwesenheit eintragen...", command=lambda: self.open_absence_dialog())
        session_menu.add_separator()
        session_menu.add_command(label="Rückgängig", accelerator="Strg+Z", command=self._undo_last)
        menubar.add_cascade(label="Sitzung", menu=session_menu)
        self._session_menu = session_menu

        view_menu = Menu(menubar, tearoff=0)
        view_menu.add_command(label="Wochenansicht", command=self._show_week_view)
        view_menu.add_command(label="Monatsübersicht", command=self._show_month_view)
        view_menu.add_command(label="Tagesliste", command=self._show_day_view)
        view_menu.add_separator()
        # Datums-Navigation: macht Strg+←/→/T entdeckbar.
        view_menu.add_command(label="Tag zurück", accelerator="Strg+←", command=lambda: self._step_date(-1))
        view_menu.add_command(label="Tag vor", accelerator="Strg+→", command=lambda: self._step_date(1))
        view_menu.add_command(label="Heute", accelerator="Strg+T", command=self.set_today_date)
        view_menu.add_separator()
        view_menu.add_command(label="Mini-Modus", accelerator="Strg+M", command=self._toggle_mini_mode)
        view_menu.add_command(label="Neu laden", accelerator="F5", command=self.update_duration)
        menubar.add_cascade(label="Ansicht", menu=view_menu)

        extras_menu = Menu(menubar, tearoff=0)
        extras_menu.add_command(label="Auswertung (Dashboard)", command=self.open_stats_dashboard)
        extras_menu.add_command(label="Projekt umbenennen...", command=lambda: self._rename_project_dialog())
        extras_menu.add_command(label="Buchungstext formulieren (KI)...", command=lambda: self.open_ai_dialog())
        self._ai_menu_index = 2
        extras_menu.add_command(label="Wochenprognose...", command=self.open_forecast_view)
        extras_menu.add_command(label="Einstellungen...", command=self.open_settings)
        menubar.add_cascade(label="Extras", menu=extras_menu)
        # Referenz für open_stats_dashboard: Eintrag während des Lazy-Starts
        # deaktivieren (Index 0 = "Auswertung (Dashboard)").
        self._extras_menu = extras_menu
        self._stats_menu_index = 0
        self._sync_ai_menu()

        help_menu = Menu(menubar, tearoff=0)
        help_menu.add_command(label="Über WoTITI", command=self._open_about)
        menubar.add_cascade(label="Hilfe", menu=help_menu)

        master.config(menu=menubar)

    def _set_stats_menu_state(self, state: str) -> None:
        """Aktiviert/deaktiviert den Auswertungs-Menüeintrag (Lazy-Start läuft)."""
        with contextlib.suppress(Exception):
            self._extras_menu.entryconfig(self._stats_menu_index, state=state)

    def _menu_load_database(self) -> None:
        """Datei → Datenbank laden…: Dateidialog + Sofort-Wechsel."""
        from tkinter import filedialog

        path = filedialog.askopenfilename(
            initialdir=PATH_TO_DATA,
            filetypes=[("SQLite Datenbank", "*.db"), ("Alle Dateien", "*.*")],
            parent=self.master,
        )
        if path:
            self._activate_database(path)

    def _on_closing(self, ask: bool = True):
        """Handle window close — stop active sessions and breaks first.

        ``ask=False``: nicht-interaktiver Shutdown (SIGTERM/SIGINT, Logout) —
        es erscheinen keine Dialoge, Sessions werden bestmöglich gestoppt.
        """
        if self._closing:
            return  # idempotent: z. B. Abmelden während des Schließen-Dialogs
        # Getippte, noch nicht gespeicherte Notiz sichern, bevor irgendetwas
        # anderes passiert (auch bei Abbruch des Dialogs kein Verlust).
        self._flush_pending_note()
        active = [k for k, v in self.session_active.items() if v]
        # Nicht-interaktiv (Abmelden/Herunterfahren/Signal): war das System
        # länger als die Idle-Schwelle unbenutzt, wie beim Idle-Auto-Stop
        # rückdatieren — sonst Stop = jetzt (None). Vor _finish_break
        # ermitteln, das den Timer-Zustand zurücksetzt.
        stop_ts = None if ask or self._break_active else self._shutdown_stop_timestamp()

        if ask and (self._break_active or active):
            msg_parts = []
            if self._break_active:
                msg_parts.append("Eine Pause ist aktiv.")
            if active:
                name, project = active[0]
                msg_parts.append(f"Session f\u00fcr '{name}' (Projekt {project}) l\u00e4uft noch.")
            msg_parts.append("Alles beenden und App schlie\u00dfen?")
            if not messagebox.askyesno("Aktive Arbeit", "\n".join(msg_parts)):
                return  # User cancelled
            if self._closing:
                # Während der Rückfrage hat Windows-Abmelden die App bereits
                # beendet (WM_SAVE_YOURSELF im Dialog-Eventloop).
                return

        if self._break_active:
            self._finish_break(play_sound=False, bring_to_front=False, auto_resume=False)

        try:
            geometry = self._full_geometry if self._mini_mode and self._full_geometry else self.master.geometry()
            if geometry:
                self.config["window_geometry"] = geometry
                save_config(self.config)
        except OSError as e:
            logger.warning("Fenstergröße konnte nicht gespeichert werden: %s", e)

        # Re-check: manual break may have closed the session already.
        active = [k for k, v in self.session_active.items() if v]
        stops_ok = True
        for n, p in active:
            if not log_stop(project=p, name=n, timestamp=stop_ts, conn=self.db_conn):
                stops_ok = False
                logger.error("Stop beim Beenden fehlgeschlagen: user=%s, project=%s", n, p)
        # Ohne diese Rückfrage ginge die Session-Zeit still verloren: der
        # offene Start würde beim nächsten Launch automatisch geschlossen,
        # ohne dass der Nutzer je vom DB-Fehler erfahren hat.
        if (
            not stops_ok
            and ask
            and not messagebox.askyesno(
                "Stop nicht gespeichert",
                "Der Session-Stop konnte nicht in der Datenbank gespeichert werden.\n"
                "Trotzdem beenden? Die Session wird beim nächsten Start "
                "auf den letzten Heartbeat geschlossen.",
            )
        ):
            return  # Abbruch: App und Session laufen weiter
        if stops_ok:
            # Sauberes Ende: Heartbeat austragen — er gilt nur für unsauber
            # beendete Läufe (close_stale_sessions schlösse sonst später einen
            # manuell nachgetragenen offenen Start auf einen veralteten
            # last_seen).
            clear_heartbeat(self.db_conn)

        self._closing = True
        if self.db_conn:
            try:
                self.db_conn.close()
                logger.info("Datenbankverbindung geschlossen.")
            except Exception as e:
                logger.error("Fehler beim Schlie\u00dfen der DB: %s", e)
        if self._mini_toplevel:
            with contextlib.suppress(Exception):
                self._mini_toplevel.destroy()
        self.master.destroy()

    def _shutdown_stop_timestamp(self) -> datetime | None:
        """Stop-Zeitpunkt beim nicht-interaktiven Beenden; ``None`` = jetzt.

        Nur rückdatiert, wenn das System bereits länger als
        ``idle_timeout_minutes`` unbenutzt war (Nutzer längst weg, z. B.
        nächtlicher Update-Neustart) — gleiche Regel wie der Idle-Auto-Stop.
        """
        if self.idle_timeout_minutes <= 0 or not self.timer_running:
            return None
        idle = get_idle_seconds()
        if idle is None or idle < self.idle_timeout_minutes * 60:
            return None
        return self._idle_backdated_stop(idle)

    def _install_session_end_handler(self) -> None:
        """Windows-Abmelden/Herunterfahren abfangen (nur win32).

        Tk übersetzt ``WM_QUERYENDSESSION`` unter Windows in das
        Fensterprotokoll ``WM_SAVE_YOURSELF`` (tkWinWm.c, seit Tk 8.4.13) und
        ruft den Handler SYNCHRON in der Nachrichtenbehandlung auf — danach
        beendet Windows den Prozess. Ohne Handler bliebe die laufende Session
        offen. Ein GUI-Prozess ohne Konsole bekommt dabei kein Signal
        (CTRL_LOGOFF/SHUTDOWN_EVENT gibt es nur für Konsolen-Prozesse).
        Unter X11 bedeutet WM_SAVE_YOURSELF dagegen nur „Zustand sichern"
        (Checkpoint) — dort würde ein Beenden stören, daher nur Windows.
        """
        if sys.platform == "win32":
            self.master.protocol("WM_SAVE_YOURSELF", self.shutdown_from_session_end)

    def shutdown_from_session_end(self):
        """Windows-Abmelden/Herunterfahren: alles sichern und sofort beenden.

        Läuft synchron während ``WM_QUERYENDSESSION`` — daher kein
        ``after()``, keine Dialoge; idempotent (Windows schickt die Nachricht an
        jedes Toplevel-Fenster).
        """
        if self._closing:
            return
        logger.info("Windows-Abmeldung/Herunterfahren — Sessions werden gestoppt.")
        self._on_closing(ask=False)

    def shutdown_from_signal(self):
        """Sauberer Stop-Pfad für SIGTERM/SIGINT (siehe main.py).

        Bewusst ohne Rückfragen — beim Logout/Shutdown darf nichts blocken,
        auch unter Windows keine askyesno-Dialoge.
        """
        if self._closing:
            return
        logger.info("Shutdown-Signal empfangen — Sessions werden gestoppt.")
        self._on_closing(ask=False)

    def _ensure_mini_toplevel(self):
        """Create the mini-mode Toplevel and its widgets on first use."""
        if self._mini_toplevel is not None:
            return

        self._mini_toplevel = Toplevel(self.master)
        self._mini_toplevel.title("WoTITI Mini")
        self._mini_toplevel.overrideredirect(True)
        self._mini_toplevel.attributes("-topmost", True)
        self._mini_toplevel.geometry(f"{self._mini_width}x{self._mini_height}")
        self._mini_toplevel.configure(bg="#C0C0C0")
        self._mini_toplevel.resizable(False, False)
        self._mini_toplevel.protocol("WM_DELETE_WINDOW", self._exit_mini_mode)
        self._mini_toplevel.withdraw()

        self._mini_toplevel.grid_rowconfigure(0, weight=1)
        self._mini_toplevel.grid_columnconfigure(0, weight=1)

        self._mini_frame = Frame(self._mini_toplevel, bg="#C0C0C0")
        self._mini_frame.grid(padx=4, pady=4, sticky="nsew")
        mini_btn = {"bg": "#D4D0C8", "fg": "black", "font": ("MS Sans Serif", 9), "relief": "raised", "borderwidth": 2}

        self._mini_start_btn = Button(
            self._mini_frame,
            text="\u25b6",
            command=self.start_session,
            width=3,
            height=1,
            bg="#D4D0C8",
            fg="green",
            font=("MS Sans Serif", 11, "bold"),
            relief="raised",
            borderwidth=2,
        )
        self._mini_start_btn.grid(row=0, column=0, padx=2, pady=2, sticky="ew")
        _ToolTip(self._mini_start_btn, "Start (Strg+S)")

        self._mini_pause_btn = Button(
            self._mini_frame,
            text="\u25ae\u25ae",
            command=self.pause_session,
            width=3,
            height=1,
            bg="#A9A9A9",
            fg="#B8860B",
            font=("MS Sans Serif", 11, "bold"),
            relief="raised",
            borderwidth=2,
            state="disabled",
        )
        self._mini_pause_btn.grid(row=0, column=1, padx=2, pady=2, sticky="ew")
        _ToolTip(self._mini_pause_btn, "Pause (Strg+P)")

        self._mini_stop_btn = Button(
            self._mini_frame,
            text="\u25a0",
            command=self.stop_session,
            width=2,
            height=1,
            bg="#A9A9A9",
            fg="red",
            font=("MS Sans Serif", 11, "bold"),
            relief="raised",
            borderwidth=2,
            state="disabled",
        )
        self._mini_stop_btn.grid(row=0, column=2, padx=2, pady=2, sticky="ew")
        _ToolTip(self._mini_stop_btn, "Stop (Strg+E)")

        self._mini_restore_btn = Button(
            self._mini_frame, text="\u25b3", command=self._toggle_mini_mode, width=2, **mini_btn
        )
        self._mini_restore_btn.grid(row=0, column=3, padx=2, pady=2, sticky="ew")
        _ToolTip(self._mini_restore_btn, "Zurück zum Hauptfenster (Strg+M)")

        self._mini_timer_label = Label(
            self._mini_frame,
            text="00:00:00",
            bg="#C0C0C0",
            fg=self.timer_time_label.cget("fg"),
            font=("MS Sans Serif", 18, "bold"),
        )
        self._mini_timer_label.grid(row=1, column=0, padx=4, pady=2, sticky="w")

        self._mini_break_label = Label(
            self._mini_frame, text="", bg="#C0C0C0", fg="#0000FF", font=("MS Sans Serif", 10, "bold")
        )
        self._mini_break_label.grid(row=1, column=1, padx=2, pady=2, sticky="w")

        self._mini_project_combo = Combobox(self._mini_frame, font=("MS Sans Serif", 9), width=7, state="readonly")
        self._mini_project_combo.grid(row=1, column=2, columnspan=2, padx=4, pady=2, sticky="ew")
        self._mini_project_combo.bind("<<ComboboxSelected>>", self._on_mini_project_selected)
        bind_type_ahead(self._mini_project_combo, self._on_mini_project_selected)

        self._mini_frame.grid_columnconfigure(0, weight=1)
        self._mini_frame.grid_columnconfigure(1, weight=0)
        self._mini_frame.grid_columnconfigure(2, weight=1)
        self._mini_frame.grid_columnconfigure(3, weight=1)

        self._mini_frame.bind("<Button-1>", self._drag_start)
        self._mini_frame.bind("<B1-Motion>", self._drag_move)
        self._mini_timer_label.bind("<Button-1>", self._drag_start)
        self._mini_timer_label.bind("<B1-Motion>", self._drag_move)

    def _clamp_mini_position(self, x: int, y: int) -> tuple[int, int]:
        """Ensure mini window coordinates are within the visible screen area."""
        screen_w = self.master.winfo_screenwidth()
        screen_h = self.master.winfo_screenheight()
        x = max(0, min(x, screen_w - self._mini_width))
        y = max(0, min(y, screen_h - self._mini_height))
        return x, y

    def _toggle_mini_mode(self):
        """Toggle between full and compact mini mode."""
        if self._mini_mode:
            self._exit_mini_mode()
        else:
            self._enter_mini_mode()

    def _sync_mini_button_states(self):
        """Mirror main window button states onto mini mode widgets."""
        if not self._mini_toplevel:
            return
        if self._break_active:
            self._mini_start_btn.config(state="normal", bg="#D4D0C8", text="\u25b6")
            self._mini_pause_btn.config(state="disabled", bg="#A9A9A9", text="\u25ae\u25ae")
            self._mini_stop_btn.config(state="normal", bg="#D4D0C8")
            self._mini_project_combo.config(state="disabled")
        elif any(self.session_active.values()):
            self._mini_start_btn.config(state="disabled", bg="#A9A9A9", text="\u25b6")
            self._mini_pause_btn.config(state="normal", bg="#D4D0C8", text="\u25ae\u25ae")
            self._mini_stop_btn.config(state="normal", bg="#D4D0C8")
            self._mini_project_combo.config(state="readonly")
        else:
            self._mini_start_btn.config(state="normal", bg="#D4D0C8", text="\u25b6")
            self._mini_pause_btn.config(state="disabled", bg="#A9A9A9", text="\u25ae\u25ae")
            self._mini_stop_btn.config(state="disabled", bg="#A9A9A9")
            self._mini_project_combo.config(state="readonly")

    def _enter_mini_mode(self):
        """Switch to compact always-on-top Toplevel; hide main window."""
        self._ensure_mini_toplevel()
        self._mini_mode = True
        self._full_geometry = self.master.geometry()

        # Sync project values, timer, break, and button states from main to mini
        self._mini_project_combo["values"] = list(self._cached_projects)
        self._mini_project_combo.set(self.project_entry.get().strip())
        self._mini_timer_label.configure(text=self.timer_time_label.cget("text"))
        self._mini_break_label.configure(text=self.break_time_label.cget("text"))
        self._sync_mini_button_states()

        # Determine position, clamped to visible screen bounds.
        self.master.update_idletasks()
        m = re.match(r"^\+(\d+)\+(\d+)$", self._mini_last_position)
        if m:
            x, y = int(m.group(1)), int(m.group(2))
        else:
            x = self.master.winfo_x()
            y = self.master.winfo_y()
        x, y = self._clamp_mini_position(x, y)
        self._mini_toplevel.geometry(f"{self._mini_width}x{self._mini_height}+{x}+{y}")
        self._mini_toplevel.deiconify()
        self._mini_toplevel.lift()
        with contextlib.suppress(Exception):
            self._mini_toplevel.focus_force()
        self.master.withdraw()

    def _exit_mini_mode(self):
        """Hide mini Toplevel, restore main window."""
        self._mini_mode = False

        # Persist mini position for the next open.
        with contextlib.suppress(Exception):
            self._mini_last_position = f"+{self._mini_toplevel.winfo_x()}+{self._mini_toplevel.winfo_y()}"
            self.config["mini_window_position"] = self._mini_last_position
            save_config(self.config)

        # Sync project selection back from mini to main — und Notiz/✓/Timer
        # für das ggf. gewechselte Projekt nachladen (sonst zeigte das
        # Notizfeld weiter das alte Projekt).
        # Leer (z. B. Liste beim Betreten leer) → Hauptauswahl unverändert
        # lassen, nie einen Namen erfinden.
        mini_project = self._mini_project_combo.get().strip()
        if mini_project and mini_project != self._last_valid_project:
            self._flush_pending_note()
            self._set_project(mini_project)
            self._load_note()
            self._refresh_duration_display()

        # Hide mini first, then restore main — avoids WM focus confusion.
        self._mini_toplevel.withdraw()

        # Restore main window geometry (guard against empty/invalid value).
        if self._full_geometry and re.match(r"^\d+x\d+\+\d+\+\d+$", self._full_geometry):
            self.master.geometry(self._full_geometry)
        self.master.deiconify()
        self.master.update_idletasks()
        self.master.lift()
        with contextlib.suppress(Exception):
            self.master.focus_force()

    def _drag_start(self, event):
        """Record starting position for window drag."""
        self._drag_data["x"] = event.x_root - self._mini_toplevel.winfo_x()
        self._drag_data["y"] = event.y_root - self._mini_toplevel.winfo_y()

    def _drag_move(self, event):
        """Move window as mouse drags."""
        x = event.x_root - self._drag_data["x"]
        y = event.y_root - self._drag_data["y"]
        self._mini_toplevel.geometry(f"+{x}+{y}")
        self._mini_last_position = f"+{x}+{y}"

    def _refresh_comboboxes(self, force=False):
        """Refresh user and project comboboxes from database (cached)."""
        if not self.db_conn:
            return
        if not force and not self._combobox_dirty:
            return
        users = get_all_users(self.db_conn)
        projects = get_all_projects(self.db_conn)
        if users != self._cached_users:
            self._cached_users = users
            self.name_entry["values"] = users
        if projects != self._cached_projects:
            self._cached_projects = projects
            self.project_entry["values"] = projects
            if self._mini_toplevel:
                self._mini_project_combo["values"] = projects
        self._combobox_dirty = False

    def _on_project_selected(self, _event=None):
        """Reagiert auf eine Auswahl in der Projekt-Combobox (Maus oder Schnellwahl).

        Läuft gerade eine Session, wird nahtlos umgeschaltet (alte stoppen, neue
        starten) — wie bei Toggl: ein Klick statt Stop → Auswahl → Start.
        """
        new_project = self.project_entry.get().strip()
        if not new_project:
            return
        running = self._running_project() if self.timer_running and not self._break_active else None
        if running and new_project != running:
            self._switch_running_project(running, new_project)
            return
        self._last_valid_project = new_project
        # Getippte Notiz unter dem ALTEN Schlüssel sichern (Flush nutzt
        # _note_loaded_key), dann für das neue Projekt laden.
        self._flush_pending_note()
        self._load_note()
        # Timer-Kachel sofort auf das neue Projekt ziehen — sonst zeigte sie
        # im Leerlauf weiter Dauer/Σ/Untertitel des vorherigen Projekts.
        self._refresh_duration_display()

    def _running_project(self) -> str | None:
        """Projekt der laufenden Session des aktuellen Benutzers (aus session_active).

        Maßgeblich für Umschalten/Stoppen — NICHT ``_last_valid_project`` (der
        Merker folgt der Auswahl, nicht der laufenden Session).
        """
        name = self._get_name_silent()
        for (n, p), active in self.session_active.items():
            if active and n == name:
                return p
        return None

    def _live_segment_start_today(self) -> float:
        """Beginn des Live-Anteils für die Tagesanzeige (Epoch-Sekunden).

        Läuft eine Session über Mitternacht, zählt für den heutigen Tag nur
        der Teil ab 00:00 — sonst zeigte die Kachel nach dem Tageswechsel
        Vortags-Zeit mit, die nach dem Stopp schlagartig wieder verschwände.
        """
        start = self.timer_start_time or time.time()
        midnight = datetime.combine(datetime.now().date(), datetime.min.time()).timestamp()
        return max(start, midnight)

    QUICK_SWITCH_SECONDS = 120

    def _switch_running_project(self, old_project: str, new_project: str) -> None:
        """Laufende Session nahtlos auf ein anderes Projekt umschalten.

        Stoppt die Session des alten Projekts JETZT und startet sofort eine
        neue für ``new_project``. Die Combobox zeigt beim Stoppen kurz wieder
        das alte Projekt, weil ``stop_session``/``start_session`` das aktive
        (Name, Projekt)-Paar aus der Combobox lesen.
        """
        name = self._get_name_silent()
        # Gerade erst gestartet (< 2 min)? Dann war es vermutlich das falsche
        # Projekt: die laufende Session umhängen statt einen Mini-Eintrag
        # von wenigen Sekunden zu hinterlassen.
        open_start = get_latest_open_start(self.db_conn, name, old_project) if name else None
        if (
            open_start is not None
            and (datetime.now() - open_start[1]).total_seconds() < self.QUICK_SWITCH_SECONDS
            and not self.session_active.get((name, new_project), False)
        ):
            start_id, start_ts = open_start
            if update_event(self.db_conn, start_id, new_project, start_ts.strftime(TIMESTAMP_FORMAT)):
                self.session_active[(name, old_project)] = False
                self.session_active[(name, new_project)] = True
                self._set_project(new_project)
                self._sync_mini_project_combo()
                self._mark_dirty()
                self._combobox_dirty = True
                self._refresh_comboboxes()
                self._force_date_refresh()
                self.write(f"Laufende Session auf »{new_project}« umgehängt (eben erst gestartet).")
                return
        self._set_project(old_project)
        self.stop_session()
        if self.session_active.get((name, old_project), False):
            return  # Stop fehlgeschlagen — nicht doppelt laufen lassen.
        self._set_project(new_project)
        self._sync_mini_project_combo()
        self.start_session()
        if self.timer_running:
            self.write(f"Projekt gewechselt: {old_project} → {new_project}.")

    def _sync_mini_project_combo(self) -> None:
        combo = getattr(self, "_mini_project_combo", None)
        if combo is not None:
            with contextlib.suppress(Exception):
                combo.set(self.project_entry.get().strip())

    def _on_mini_project_selected(self, _event=None) -> None:
        """Projektwahl im Mini-Modus: bei laufender Session direkt umschalten."""
        new_project = self._mini_project_combo.get().strip()
        if not new_project:
            return
        running = self._running_project() if self.timer_running and not self._break_active else None
        if running and new_project != running:
            # stop/start lesen im Mini-Modus die Mini-Combobox — für den Stop
            # kurz auf das alte Projekt zurücksetzen; _switch_running_project
            # zieht beide Comboboxen danach auf das neue Projekt.
            self._mini_project_combo.set(running)
            self._switch_running_project(running, new_project)
        else:
            self._set_project(new_project)
            self._flush_pending_note()
            self._load_note()
            self._refresh_duration_display()

    def _on_name_selected(self, _event=None):
        """Reagiert auf einen Benutzerwechsel in der Name-Combobox.

        Sichert eine getippte Notiz unter dem alten Benutzer (Flush nutzt
        _note_loaded_key) und lädt danach ALLES für den neuen Benutzer neu —
        auch Timer-/Gesamt-/Pausen-Label, sonst zeigen sie bis zu 30 s die
        Werte des vorherigen Benutzers.
        """
        self._flush_pending_note()
        self._force_date_refresh()

    def _validate_new_name(self, raw: str, kind: str, parent) -> tuple[str | None, bool]:
        """Zentrale Prüfung eines NEU anzulegenden Benutzer-/Projektnamens.

        Getrimmt, nicht leer, nur ``NAME_PATTERN``-Zeichen — und kein
        Case-Duplikat eines bestehenden (auch ausgeblendeten) Eintrags:
        ``check_user``/``check_project`` vergleichen case-sensitiv, „kunde"
        neben „Kunde" verteilte die Zeiten still auf zwei Einträge.

        Rückgabe ``(name, existed)``: ``name=None`` → abgelehnt (Hinweis wurde
        gezeigt); ``existed=True`` → ein ausgeblendeter Eintrag gleichen
        Namens wurde auf Wunsch wieder eingeblendet (nicht neu anlegen).
        """
        label = "Benutzer" if kind == "user" else "Projekt"
        name = (raw or "").strip()
        if not name:
            messagebox.showwarning("Fehler", f"{label}name darf nicht leer sein.", parent=parent)
            return None, False
        if not NAME_PATTERN.match(name):
            messagebox.showwarning(
                "Ungültiger Name", "Name darf nur Buchstaben, Zahlen, Leerzeichen, - und _ enthalten.", parent=parent
            )
            return None, False
        getter = get_all_users if kind == "user" else get_all_projects
        active = getter(self.db_conn)
        match = next((e for e in getter(self.db_conn, include_archived=True) if e.casefold() == name.casefold()), None)
        if match is None:
            return name, False
        if match in active:
            messagebox.showwarning("Bereits vorhanden", f"{label} »{match}« gibt es bereits.", parent=parent)
            return None, False
        if not messagebox.askyesno(
            "Ausgeblendet",
            f"{label} »{match}« gibt es bereits, ist aber ausgeblendet.\n\nWieder einblenden?",
            parent=parent,
        ):
            return None, False
        if not set_archived(self.db_conn, kind, match, False):
            messagebox.showerror("Fehler", f"{label} konnte nicht eingeblendet werden.", parent=parent)
            return None, False
        return match, True

    def _name_dialog(self, title: str, prompt: str, on_ok) -> None:
        """Kleiner Eingabedialog (Name + Anlegen/Abbrechen) für neue Einträge.

        ``on_ok(raw, win)`` prüft/legt an und schließt den Dialog selbst.
        """
        win = Toplevel(self.master)
        win.title(title)
        win.configure(bg="#C0C0C0")
        # Unsichtbar aufbauen: _fit_and_center zeigt den Dialog erst fertig
        # zentriert — sonst blitzt er leer an der WM-Standardposition auf.
        win.withdraw()
        win.transient(self.master)

        lbl_cfg = {"bg": "#C0C0C0", "fg": "black", "font": ("MS Sans Serif", 10)}
        btn_cfg = {"bg": "#D4D0C8", "fg": "black", "font": ("MS Sans Serif", 10), "relief": "raised", "borderwidth": 2}

        Label(win, text=prompt, **lbl_cfg).pack(pady=(14, 4), padx=12, anchor="w")
        name_entry = Entry(win, bg="#FFFFFF", fg="black", font=("MS Sans Serif", 10), relief="sunken", borderwidth=2)
        name_entry.pack(fill="x", padx=12)
        name_entry.focus_set()

        def _create():
            on_ok(name_entry.get(), win)

        btn_frame = Frame(win, bg="#C0C0C0")
        btn_frame.pack(pady=12)
        Button(btn_frame, text="Anlegen", command=_create, **btn_cfg).pack(side="left", padx=5)
        Button(btn_frame, text="Abbrechen", command=win.destroy, **btn_cfg).pack(side="left", padx=5)
        win.bind("<Escape>", lambda _e: win.destroy())
        # Return = Anlegen — außer der Fokus liegt auf einem Button (Tab-
        # Navigation): dann gewinnt der fokussierte Button.
        win.bind("<Return>", lambda e: self._on_dialog_return(e, _create))
        # NACH dem Inhaltsaufbau: Größe an Inhalt anpassen + zentrieren.
        self._fit_and_center(win, min_w=360)

    def _add_project_dialog(self):
        """Kleiner Dialog zum Anlegen eines neuen Projekts (ohne Session-Start)."""
        if not self.db_conn:
            self.write("Keine Datenbankverbindung.", error=True)
            return

        def _ok(raw, win):
            project, existed = self._validate_new_name(raw, "project", win)
            if project is None:
                return
            if not existed and check_project(self.db_conn, project) is None:
                messagebox.showerror("Fehler", "Projekt konnte nicht angelegt werden.", parent=win)
                return
            self.write(f"Projekt wieder eingeblendet: {project}" if existed else f"Projekt angelegt: {project}")
            self._combobox_dirty = True
            self._refresh_comboboxes(force=True)
            win.destroy()
            # Während einer Pause hängt deren Wiederaufnahme am Projekt —
            # dann nur anlegen, nicht umschalten.
            if self._break_active:
                return
            # Wie eine normale Auswahl behandeln: Notiz/Timer nachladen bzw.
            # eine laufende Session direkt auf das neue Projekt umschalten.
            if self._mini_mode and self._mini_project_combo is not None:
                self._mini_project_combo.set(project)
                self._on_mini_project_selected()
            else:
                self.project_entry.set(project)
                self._on_project_selected()

        self._name_dialog("Neues Projekt", "Projektname:", _ok)

    def _add_user_dialog(self):
        """Kleiner Dialog zum Anlegen eines neuen Benutzers (analog Projekt)."""
        if not self.db_conn:
            self.write("Keine Datenbankverbindung.", error=True)
            return

        def _ok(raw, win):
            user, existed = self._validate_new_name(raw, "user", win)
            if user is None:
                return
            if not existed and check_user(self.db_conn, user) is None:
                messagebox.showerror("Fehler", "Benutzer konnte nicht angelegt werden.", parent=win)
                return
            self.write(f"Benutzer wieder eingeblendet: {user}" if existed else f"Benutzer angelegt: {user}")
            self._combobox_dirty = True
            self._refresh_comboboxes(force=True)
            win.destroy()
            # Laufende Session/Pause hängt am (Benutzer, Projekt)-Paar — dann
            # nur anlegen; die Auswahl ist ohnehin gesperrt.
            if any(self.session_active.values()) or self._break_active:
                return
            self.name_entry.set(user)
            self._on_name_selected()

        self._name_dialog("Neuer Benutzer", "Benutzername:", _ok)

    def _show_user_menu(self, event=None) -> str:
        """Kontextmenü am Benutzerfeld: Neuer Benutzer."""
        menu = Menu(self.master, tearoff=0)
        menu.bind("<Unmap>", lambda _e: menu.after_idle(menu.destroy))
        menu.add_command(label="Neuer Benutzer...", command=self._add_user_dialog)
        x = event.x_root if event is not None else self.name_entry.winfo_rootx()
        y = event.y_root if event is not None else self.name_entry.winfo_rooty() + self.name_entry.winfo_height()
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()
        return "break"

    # ----- Projekt-Aktionen (Rechtsklick auf das Projektfeld) -----
    def _show_project_menu(self, event=None) -> str:
        """Kontextmenü am Projektfeld: Neu / Umbenennen / Ausblenden."""
        project = self._get_project_silent()
        menu = Menu(self.master, tearoff=0)
        # Tk räumt Menüs nicht selbst ab (Muster aus day_list.py).
        menu.bind("<Unmap>", lambda _e: menu.after_idle(menu.destroy))
        # Während einer Pause hängt deren Wiederaufnahme am Projektnamen —
        # dann keine Projekt-Aktionen (das Feld selbst ist dann auch gesperrt).
        locked = self._break_active
        menu.add_command(
            label="Neues Projekt...", state="disabled" if locked else "normal", command=self._add_project_dialog
        )
        state = "normal" if project and not locked else "disabled"
        menu.add_command(
            label=f"»{project or ''}« umbenennen...",
            state=state,
            command=lambda: self._rename_project_dialog(project),
        )
        menu.add_command(
            label=f"»{project or ''}« ausblenden",
            state=state,
            command=lambda: self._hide_project(project),
        )
        x = event.x_root if event is not None else self.project_entry.winfo_rootx()
        y = event.y_root if event is not None else self.project_entry.winfo_rooty() + self.project_entry.winfo_height()
        try:
            menu.tk_popup(x, y)
        finally:
            menu.grab_release()
        return "break"

    def _project_is_running(self, project: str) -> bool:
        """True, wenn ``project`` eine laufende Session hat ODER irgendeine
        Pause offen ist — eine manuelle Pause setzt session_active auf False,
        hängt aber über ``_last_break_project`` weiter am Projektnamen."""
        if self._break_active:
            return True
        return any(active and p == project for (_n, p), active in self.session_active.items())

    def _hide_project(self, project: str | None) -> None:
        """Projekt aus den Auswahllisten ausblenden (Daten bleiben) — mit Undo."""
        if not project or not self.db_conn:
            return
        if self._project_is_running(project):
            self.write("Projekt hat eine laufende Session oder Pause — zuerst stoppen.", error=True)
            return
        remaining = [p for p in get_all_projects(self.db_conn) if p != project]
        if not remaining:
            # Sonst bliebe die Auswahlliste leer (und es müsste ein Name erfunden werden).
            self.write("Das letzte sichtbare Projekt kann nicht ausgeblendet werden.", error=True)
            return
        if not set_archived(self.db_conn, "project", project, True):
            self.write("Projekt konnte nicht ausgeblendet werden.", error=True)
            return
        self._combobox_dirty = True
        self._refresh_comboboxes(force=True)
        self.project_entry.set(remaining[0])
        self._on_project_selected()
        self._flash_status(
            f"Projekt »{project}« ausgeblendet (Einstellungen → Verwaltung blendet es wieder ein).",
            undo=lambda: set_archived(self.db_conn, "project", project, False),
        )

    def _rename_project_dialog(self, old: str | None = None) -> None:
        """Projekt umbenennen — existiert der neue Name, werden beide zusammengeführt.

        Typischer Fall: Tippfehler-Duplikat („Kundensuport" → „Kundensupport").
        Alle Sessions, Pausen und Tagesnotizen wandern mit; die Projektfarbe
        der Wochenansicht ebenfalls.
        """
        if not self.db_conn:
            self._warn_no_database()
            return
        old = old or self._get_project_silent()
        if not old:
            return
        if self._project_is_running(old):
            messagebox.showinfo(
                "Projekt umbenennen",
                f"»{old}« hat eine laufende Session oder Pause — bitte zuerst stoppen.",
                parent=self.master,
            )
            return
        win = Toplevel(self.master)
        win.title("Projekt umbenennen")
        win.configure(bg="#C0C0C0")
        win.withdraw()
        win.transient(self.master)
        lbl_cfg = {"bg": "#C0C0C0", "fg": "black", "font": ("MS Sans Serif", 10)}
        btn_cfg = {"bg": "#D4D0C8", "fg": "black", "font": ("MS Sans Serif", 10), "relief": "raised", "borderwidth": 2}

        Label(win, text=f"Neuer Name für »{old}«:", **lbl_cfg).pack(pady=(14, 4), padx=12, anchor="w")
        name_combo = Combobox(win, font=("MS Sans Serif", 10))
        name_combo["values"] = [p for p in get_all_projects(self.db_conn, include_archived=True) if p != old]
        name_combo.set(old)
        name_combo.pack(fill="x", padx=12)
        name_combo.focus_set()
        name_combo.select_range(0, END)
        hint = Label(
            win,
            text="Bestehenden Namen wählen = Projekte zusammenführen.",
            bg="#C0C0C0",
            fg="#404040",
            font=("MS Sans Serif", 8),
        )
        hint.pack(padx=12, pady=(4, 0), anchor="w")

        def _apply():
            new = name_combo.get().strip()
            if not new or new == old:
                win.destroy()
                return
            if not NAME_PATTERN.match(new):
                messagebox.showwarning(
                    "Ungültiger Name", "Name darf nur Buchstaben, Zahlen, Leerzeichen, - und _ enthalten.", parent=win
                )
                return
            existing = get_all_projects(self.db_conn, include_archived=True)
            # Nur Groß-/Kleinschreibung weicht von einem ANDEREN Projekt ab
            # („kunde" bei bestehendem „Kunde")? Dann ist dieses gemeint —
            # zusammenführen statt ein Case-Duplikat anzulegen.
            case_match = next((e for e in existing if e != old and e.casefold() == new.casefold()), None)
            if case_match is not None:
                new = case_match
            if new in existing and not messagebox.askyesno(
                "Projekte zusammenführen",
                f"»{new}« existiert bereits.\n\nAlle Zeiten und Notizen von »{old}« zu »{new}« verschieben "
                f"und »{old}« entfernen?\n\nDas lässt sich nicht rückgängig machen.",
                parent=win,
            ):
                return
            self._flush_pending_note()
            ok, result = rename_project(self.db_conn, old, new)
            if not ok:
                messagebox.showerror("Fehler", result, parent=win)
                return
            colors = self.config.get("project_colors")
            if isinstance(colors, dict) and old in colors:
                color = colors.pop(old)
                colors.setdefault(new, color)
                self._save_config_safe(self.config)
            win.destroy()
            self._combobox_dirty = True
            self._refresh_comboboxes(force=True)
            if self._get_project_silent() == old or self._last_valid_project == old:
                self._set_project(new)
            if self.config.get("default_project") == old:
                self.config["default_project"] = new
                self._save_config_safe(self.config)
            self._invalidate_duration_cache()
            self._total_cache_key = None
            self._force_date_refresh()
            if result == "merged":
                self._flash_status(f"»{old}« mit »{new}« zusammengeführt.")
            else:
                self._flash_status(
                    f"Projekt »{old}« in »{new}« umbenannt.",
                    undo=lambda: self._undo_rename(new, old),
                )

        btn_frame = Frame(win, bg="#C0C0C0")
        btn_frame.pack(pady=12)
        Button(btn_frame, text="Umbenennen", command=_apply, **btn_cfg).pack(side="left", padx=5)
        Button(btn_frame, text="Abbrechen", command=win.destroy, **btn_cfg).pack(side="left", padx=5)
        win.bind("<Escape>", lambda _e: win.destroy())
        win.bind("<Return>", lambda e: self._on_dialog_return(e, _apply))
        self._fit_and_center(win, min_w=380)

    def _undo_rename(self, current: str, original: str) -> bool:
        if self._project_is_running(current):
            self.write(f"»{current}« hat eine laufende Session oder Pause — zuerst stoppen.", error=True)
            return False
        if original in get_all_projects(self.db_conn, include_archived=True):
            # Inzwischen neu angelegt — Rückbenennen wäre ein stilles Zusammenführen.
            self.write(f"»{original}« existiert inzwischen wieder — Umbenennen nicht rückgängig.", error=True)
            return False
        ok, _ = rename_project(self.db_conn, current, original)
        if ok:
            colors = self.config.get("project_colors")
            if isinstance(colors, dict) and current in colors:
                colors[original] = colors.pop(current)
                self._save_config_safe(self.config)
            if self._get_project_silent() == current:
                self._set_project(original)
            if self.config.get("default_project") == current:
                self.config["default_project"] = original
                self._save_config_safe(self.config)
        return ok

    # ----- Settings Window -----
    def open_settings(self):
        """Open the settings/configuration window."""
        # Kompletter Dialog lebt in settings_dialog.py (SettingsDialog,
        # WeekView-Backref-Muster); dieser Stub bleibt als stabiler
        # Einstiegspunkt für Menü und Tests.
        SettingsDialog(self)

    # ----- About Dialog -----
    def _open_about(self, parent=None):
        """Show the About dialog with version and author info."""
        about = Toplevel(parent or self.master)
        about.title("Über WoTITI")
        about.configure(bg="#C0C0C0")
        ref = parent or self.master
        about.withdraw()  # erst fertig zentriert zeigen (s. _fit_and_center)
        about.transient(ref)
        about.bind("<Escape>", lambda _e: about.destroy())
        about.resizable(False, False)

        lbl = {"bg": "#C0C0C0", "fg": "black"}

        Label(about, text="WoTITI", font=("MS Sans Serif", 18, "bold"), **lbl).pack(pady=(15, 2))
        Label(about, text="Work Time Timer", font=("MS Sans Serif", 10), **lbl).pack()
        Label(about, text=f"Version {APP_VERSION}", font=("MS Sans Serif", 10), **lbl).pack(pady=(10, 2))
        Label(about, text=f"Autor: {APP_AUTHOR}", font=("MS Sans Serif", 10), **lbl).pack()
        Label(about, text=f"Lizenz: {APP_LICENSE}", font=("MS Sans Serif", 9), fg="#555555", bg="#C0C0C0").pack(
            pady=(2, 0)
        )
        Label(
            about,
            text="Lokale Zeiterfassung mit Pomodoro und Analysen",
            font=("MS Sans Serif", 8),
            fg="#555555",
            bg="#C0C0C0",
        ).pack(pady=(8, 0))

        Button(
            about,
            text="Schließen",
            command=about.destroy,
            bg="#D4D0C8",
            fg="black",
            font=("MS Sans Serif", 10),
            relief="raised",
            borderwidth=2,
        ).pack(pady=(15, 10))
        # NACH dem Inhaltsaufbau: Größe an Inhalt anpassen + zentrieren.
        self._fit_and_center(about, min_w=360, ref=ref)
        # Grabs stapeln nicht: wurde der Dialog aus den Einstellungen geöffnet,
        # muss deren Grab nach dem Schließen wiederhergestellt werden — sonst
        # ist der Einstellungsdialog danach nicht mehr modal.
        if parent is not None:
            about.wait_window()
            if parent.winfo_exists():
                parent.grab_set()

    # ----- Session management -----
    def _set_timer_color(self, state: str) -> None:
        """Set timer fg color + Status-Text based on session state: 'idle', 'running', 'break'."""
        colors = {"idle": "#666666", "running": "#008000", "break": "#B58900"}
        labels = {"idle": "Leerlauf", "running": "Läuft", "break": "Pause"}
        fg = colors.get(state, "red")
        self.timer_time_label.config(fg=fg)
        mini_label = getattr(self, "_mini_timer_label", None)
        if mini_label is not None:
            mini_label.config(fg=fg)
        self._timer_state_text = labels.get(state, "")
        # Wenn keine Session aktiv ist, zeigt der Untertitel direkt den Status.
        if state != "running":
            self.timer_subtitle_label.config(text=self._timer_subtitle_text(self._get_project_silent()), fg=fg)
        else:
            self.timer_subtitle_label.config(fg="#000000")

    def _timer_subtitle_text(self, project: str | None) -> str:
        """Untertitel der Timer-Kachel: Status · Projekt (ohne Benutzername).

        Im Leerlauf auf einem anderen Tag steht statt »Leerlauf« das Datum —
        der große Timer zeigt dann die Zeit DIESES Tages.
        """
        state = self._timer_state_text
        if state == "Leerlauf" and not self._is_viewing_today():
            d = datetime.strptime(self._get_selected_date(), UI_DATE_FORMAT)
            state = f"{_WEEKDAYS_DE[d.weekday()]} {d:%d.%m.%Y}"
        return f"{state} \u00b7 {project}" if project else state

    def _set_button_state_idle(self):
        """Set buttons to idle state: Start enabled, Pause+Stop disabled."""
        self._set_timer_color("idle")
        self.master.title(WINDOW_TITLE_IDLE)
        self.start_button.config(state="normal", bg="#D4D0C8", text="\u25b6 Start")
        self.pause_button.config(state="disabled", bg="#A9A9A9", text="\u25ae\u25ae Pause")
        self.stop_button.config(state="disabled", bg="#A9A9A9")
        if self._mini_toplevel:
            self._mini_start_btn.config(state="normal", bg="#D4D0C8", text="\u25b6")
            self._mini_pause_btn.config(state="disabled", bg="#A9A9A9", text="\u25ae\u25ae")
            self._mini_stop_btn.config(state="disabled", bg="#A9A9A9")
            self._mini_project_combo.config(state="readonly")
        # Immer readonly (Dropdown-Liste), nie frei tippbar — siehe __init__.
        self.project_entry.config(state="readonly")
        self.name_entry.config(state="readonly")
        self.new_project_button.config(state="normal")

    def _set_button_state_running(self):
        """Set buttons to running state: Start disabled, Pause+Stop enabled."""
        self._set_timer_color("running")
        self.master.title(WINDOW_TITLE_RUNNING)
        self.start_button.config(state="disabled", bg="#A9A9A9", text="\u25b6 Start")
        self.pause_button.config(state="normal", bg="#D4D0C8", text="\u25ae\u25ae Pause")
        self.stop_button.config(state="normal", bg="#D4D0C8")
        if self._mini_toplevel:
            self._mini_start_btn.config(state="disabled", bg="#A9A9A9", text="\u25b6")
            self._mini_pause_btn.config(state="normal", bg="#D4D0C8", text="\u25ae\u25ae")
            self._mini_stop_btn.config(state="normal", bg="#D4D0C8")
            self._mini_project_combo.config(state="readonly")
        # readonly: Projekt bleibt WÄHLBAR (Auswahl schaltet die laufende
        # Session um, siehe _on_project_selected).
        self.project_entry.config(state="readonly")
        self.new_project_button.config(state="normal")
        # Benutzerwechsel während laufender Session sperren — Pause/Stop würden
        # sonst auf das falsche (Name, Projekt)-Paar wirken.
        self.name_entry.config(state="disabled")

    def _set_button_state_break(self):
        """Set buttons to break state: Start='Resume', Pause disabled, Stop enabled."""
        self._set_timer_color("break")
        self.master.title(WINDOW_TITLE_BREAK)
        self.start_button.config(state="normal", bg="#D4D0C8", text="\u25b6 Weiter")
        self.pause_button.config(state="disabled", bg="#A9A9A9", text="\u25ae\u25ae Pause")
        self.stop_button.config(state="normal", bg="#D4D0C8")
        if self._mini_toplevel:
            self._mini_start_btn.config(state="normal", bg="#D4D0C8", text="\u25b6")
            self._mini_pause_btn.config(state="disabled", bg="#A9A9A9", text="\u25ae\u25ae")
            self._mini_stop_btn.config(state="normal", bg="#D4D0C8")
            self._mini_project_combo.config(state="disabled")
        self.project_entry.config(state="disabled")
        self.name_entry.config(state="disabled")
        self.new_project_button.config(state="disabled")

    def _warn_no_database(self) -> None:
        """Sichtbarer Hinweis im Start-ohne-DB-Modus statt stummem Abbruch.

        Der Nein-Pfad beim App-Start (fehlende DB nicht neu anlegen) lässt
        die Buttons aktiv — ein Klick muss erklären, warum nichts passiert
        (die Startmeldung ist längst weggescrollt bzw. selbstgelöscht).
        """
        self.write("Keine Datenbank geladen — Einstellungen → Laden.", error=True)

    def start_session(self):
        if not self.db_conn:
            self._warn_no_database()
            return
        # Getippte, noch nicht gespeicherte Notiz sichern, bevor ein Reload
        # (Start ODER Fortsetzen) sie überschreibt.
        self._flush_pending_note()
        if self._break_active:
            # Start button acts as Resume during a break — always resume.
            # Resume läuft am realen heutigen Tag — Anzeige mitziehen.
            self._jump_view_to_today()
            self._finish_break(play_sound=True, bring_to_front=True, force_resume=True)
            return
        project = self.get_project()
        name = self.get_name()
        if project is not None and name:
            if self.session_active.get((name, project), False):
                self.write("Session bereits gestartet. Bitte zuerst stoppen.", error=True)
            else:
                # Phase 1.3: ``date`` wird in der DB-Schicht aus dem realen
                # Zeitstempel (datetime.now) abgeleitet — UI-Datumsfeld
                # ist hier nur Anzeige/Filter und nicht Schreib-Quelle.
                logger.info("Session gestartet: user=%s, project=%s", name, project)
                if not log_start(project=project, name=name, conn=self.db_conn):
                    # DB-Schreiben fehlgeschlagen — UI nicht auf "aktiv" setzen,
                    # damit App- und DB-Zustand nicht auseinanderlaufen.
                    self.write("Session konnte nicht gestartet werden (DB-Fehler).", error=True)
                    return
                self._mark_dirty()
                # Zeigte das Datumsfeld noch einen anderen Tag, springt es
                # jetzt auf heute — sonst fröre die Anzeige ein (das
                # _is_viewing_today-Gate im Timer-Tick griffe jede Sekunde).
                self._jump_view_to_today()
                self.session_active[(name, project)] = True
                # Merker synchron halten (z. B. Start nach programmatischem set).
                self._last_valid_project = project
                self._remember_last_project(project)
                self.timer_running = True
                self.timer_start_time = time.time()
                self._session_started_ts = time.time()
                self._idle_check_counter = 0
                self._pomodoro_cycles = 0
                if self.pomodoro_enabled and self._pomodoro_work_deadline_ts <= 0:
                    self._pomodoro_work_deadline_ts = time.time() + (self.pomodoro_work_minutes * 60)
                self._combobox_dirty = True
                self._refresh_comboboxes()
                self._force_date_refresh()
                self._set_button_state_running()
                # Start aus dem Leerlauf: sofort neu ticken, damit die Anzeige
                # nicht bis zum nächsten (langsameren) Leerlauf-Tick wartet.
                self._reschedule_timer(0)

    def stop_session(self, stop_timestamp: datetime | None = None):
        """End the session completely. If a break is active, close it first without auto-resume.

        ``stop_timestamp``: optionaler rückdatierter Stop-Zeitpunkt (Idle-/
        Standby-Auto-Stop). ``None`` = jetzt. Die ``date``-Spalte wird in der
        DB-Schicht aus dem Zeitstempel abgeleitet (mitternachts-sicher).
        """
        self._flush_pending_note()
        if self._break_active:
            self._finish_break(play_sound=False, bring_to_front=False, auto_resume=False)

        if not self.db_conn:
            self._warn_no_database()
            return
        project = self.get_project()
        name = self.get_name()
        if project is not None and name:
            if not self.session_active.get((name, project), False):
                # Session may already be closed (e.g. manual break closed it).
                self._set_button_state_idle()
                return
            logger.info("Session gestoppt: user=%s, project=%s", name, project)
            if not log_stop(project=project, name=name, timestamp=stop_timestamp, conn=self.db_conn):
                # Stop-Event konnte nicht geschrieben werden: warnen, UI dennoch
                # zurücksetzen (verwaiste Sessions werden beim nächsten Start
                # via close_stale_sessions repariert).
                self.write("Stop konnte nicht gespeichert werden (DB-Fehler).", error=True)
            self._mark_dirty()
            self.session_active[(name, project)] = False
            self.timer_running = False
            self._session_started_ts = 0.0
            self._idle_check_counter = 0
            self._pomodoro_work_deadline_ts = 0.0
            self._paused_pomodoro_remaining_seconds = 0
            self._pomodoro_cycles = 0
            self._force_date_refresh()
            self._set_button_state_idle()

    def pause_session(self):
        """Start a manual break. Does not resume — use Start for that."""
        if not self.db_conn:
            self._warn_no_database()
            return
        self._flush_pending_note()
        if self._break_active:
            return

        if not self.timer_running:
            self.write("Keine laufende Session für Pause vorhanden.", error=True)
            return
        self._start_break(
            break_kind="manual",
            break_minutes=0,
            is_auto=False,
            source_label="custom_break",
            timed_break=False,
        )

    def _start_break(
        self,
        break_kind: str,
        break_minutes: int,
        is_auto: bool,
        source_label: str,
        timed_break: bool = True,
    ):
        """Start a break phase and persist it in break_events."""
        if self._break_active or not self.db_conn:
            logger.debug("_start_break aborted: break_active=%s, db=%s", self._break_active, bool(self.db_conn))
            return
        # Automatischer Pomodoro-Wechsel darf eine gerade getippte Notiz nicht
        # verlieren (der folgende Refresh lädt das Notizfeld neu).
        self._flush_pending_note()

        project = self._get_project_silent()
        name = self._get_name_silent()
        date = self.get_date()
        if not project or not name or not date:
            logger.warning("_start_break aborted: project=%s, name=%s, date=%s", project, name, date)
            return

        # Close stale breaks that may linger from a crashed session.
        stale = get_open_break(project=project, name=name, conn=self.db_conn)
        if stale is not None:
            logger.info("Closing stale open break #%s before starting new break.", stale["id"])
            log_break_stop(project=project, name=name, conn=self.db_conn)

        if self.session_active.get((name, project), False):
            if source_label == "custom_break":
                # Manual break: stop the session so pause time is NOT work time.
                log_stop(project=project, name=name, date=date, conn=self.db_conn)
                self.session_active[(name, project)] = False
                self._session_started_ts = 0.0
            # For pomodoro_break: session stays open in DB (break = work time).
            # timer_start_time bleibt bewusst erhalten — die Anzeige zählt
            # während der Pomodoro-Pause weiter (siehe update_timer_realtime)
            # und _finish_break darf sie nicht auf null zurücksetzen.
            self.timer_running = False

        self._break_active = True
        self._current_break_kind = break_kind
        self._current_break_source = source_label
        self._break_started_ts = time.time()
        self._break_end_ts = self._break_started_ts + max(1, int(break_minutes) * 60) if timed_break else 0.0
        self._last_break_project = project
        self._last_break_user = name

        if self.pomodoro_enabled and break_kind == "manual":
            remaining = (
                max(1, int(self._pomodoro_work_deadline_ts - time.time()))
                if self._pomodoro_work_deadline_ts
                else max(1, self.pomodoro_work_minutes * 60)
            )
            self._paused_pomodoro_remaining_seconds = remaining
            self._pomodoro_work_deadline_ts = 0.0

        log_break_start(
            project=project,
            name=name,
            break_kind=break_kind,
            is_auto=is_auto,
            source=source_label,
            pomodoro_cycle=self._pomodoro_cycles if self.pomodoro_enabled else None,
            work_interval_minutes=self.pomodoro_work_minutes if self.pomodoro_enabled else None,
            conn=self.db_conn,
        )
        self._mark_dirty()

        self._set_button_state_break()

        self._play_pause_sound()
        self._bring_main_window_to_front()
        if timed_break:
            self.write(f"Pause gestartet ({break_minutes} min).")
        else:
            self.write("Manuelle Pause gestartet.")

    def _finish_break(
        self, play_sound: bool = True, bring_to_front: bool = True, auto_resume: bool = True, force_resume: bool = False
    ):
        """Finish an active break. Resume if auto_resume or force_resume."""
        if not self._break_active or not self.db_conn:
            return
        # Wie in _start_break: Pausen-Ende triggert _force_date_refresh → _load_note.
        self._flush_pending_note()

        project = self._last_break_project or self._get_project_silent()
        name = self._last_break_user or self._get_name_silent()
        date = self.get_date() or datetime.today().strftime(UI_DATE_FORMAT)
        if not project or not name:
            return

        log_break_stop(project=project, name=name, conn=self.db_conn)
        self._mark_dirty()
        ended_kind = self._current_break_kind
        self._break_active = False
        self._break_end_ts = 0.0
        self._break_started_ts = 0.0
        self.break_time_label.config(text="")
        if self._mini_toplevel:
            self._mini_break_label.config(text="")

        if play_sound:
            self._play_pause_sound()
        if bring_to_front:
            self._bring_main_window_to_front()

        # Decide whether to resume the work session.
        ended_source = self._current_break_source
        self._current_break_source = ""
        should_resume = force_resume or (
            auto_resume and (ended_kind == "manual" or (self.pomodoro_auto_break and self.pomodoro_enabled))
        )

        if should_resume:
            if ended_source == "custom_break":
                # Manual break: session was stopped, so re-open it.
                log_start(project=project, name=name, date=date, conn=self.db_conn)
                self.session_active[(name, project)] = True
                self._session_started_ts = time.time()
                # Neues DB-Segment → Anzeige zählt ab jetzt (gespeicherte Zeit
                # kommt über daily_dur zurück).
                self.timer_start_time = time.time()
            # For pomodoro_break: session was never stopped, no DB write needed —
            # timer_start_time bleibt unangetastet, damit die Anzeige die
            # Vor-Pausen-Zeit + Pause (= Arbeitszeit) weiterzählt statt ab null.
            self.timer_running = True
            if self.timer_start_time is None:
                self.timer_start_time = time.time()
            if ended_kind == "manual" and self._paused_pomodoro_remaining_seconds > 0:
                self._pomodoro_work_deadline_ts = time.time() + self._paused_pomodoro_remaining_seconds
            else:
                self._pomodoro_work_deadline_ts = time.time() + (self.pomodoro_work_minutes * 60)
            self._paused_pomodoro_remaining_seconds = 0
            self._set_button_state_running()
            self.write("Pause beendet. Session fortgesetzt.")
        else:
            # Not resuming. If session is still active (pomodoro break didn't
            # stop it), close it now to avoid a stuck state.
            if self.session_active.get((name, project), False):
                log_stop(project=project, name=name, date=date, conn=self.db_conn)
                self.session_active[(name, project)] = False
                self.timer_running = False
                self._session_started_ts = 0.0
                self._pomodoro_work_deadline_ts = 0.0
                self._paused_pomodoro_remaining_seconds = 0
            self._set_button_state_idle()
            self.write("Pause beendet.")

        self._force_date_refresh()

    def _reconcile_pomodoro_runtime(self, was_enabled: bool):
        """Live-Pomodoro-Zustand nach einer Settings-Änderung angleichen.

        POM-01: Wird Pomodoro während einer laufenden Session deaktiviert, muss
        ein bereits geplanter Work-Deadline verworfen und eine aktive
        Pomodoro-Pause (nicht-manuell) beendet werden, wobei die noch offene
        Session erhalten bleibt. Sonst liefe der getimte Pausen-Countdown weiter
        und _finish_break würde die Session stoppen statt sie fortzusetzen
        (stiller Session-Verlust)."""
        if was_enabled and not self.pomodoro_enabled:
            if self._break_active and self._current_break_kind != "manual":
                # force_resume, da pomodoro_enabled jetzt False ist und der
                # normale Resume-Pfad die Session sonst stoppen würde.
                self._finish_break(force_resume=True)
            self._pomodoro_work_deadline_ts = 0.0
            self._paused_pomodoro_remaining_seconds = 0

    def _bring_main_window_to_front(self):
        """Bring the visible window to front when break starts/ends."""
        try:
            if self._mini_mode:
                self._mini_toplevel.lift()
                self._mini_toplevel.focus_force()
            else:
                self.master.deiconify()
                self.master.lift()
                self.master.attributes("-topmost", True)
                self.master.after(250, lambda: self.master.attributes("-topmost", False))
                self.master.focus_force()
        except Exception as e:
            logger.warning("Window focus failed: %s", e)

    def raise_main_window_from_second_instance(self):
        """Raise main or mini tkinter window (second EXE / IPC). Does not touch browser/Dash."""
        self._bring_main_window_to_front()
        if sys.platform.startswith("win"):
            try:
                import ctypes

                if self._mini_mode and self._mini_toplevel:
                    hwnd = int(self._mini_toplevel.winfo_id())
                else:
                    hwnd = int(self.master.winfo_id())
                ctypes.windll.user32.SetForegroundWindow(hwnd)
            except Exception as e:
                logger.debug("SetForegroundWindow (best effort): %s", e)

    def _preload_sound(self):
        """Cache sound path and player executable for instant playback."""
        path = self._resolve_sound_path(self.pomodoro_sound_local_path)
        if not path or not os.path.isfile(path):
            logger.warning("Configured sound file not found: %s", path)
            # Fallback to packaged default sound for standalone builds.
            fallback_path = self._resolve_sound_path("sounds/StartupSound.wav")
            if fallback_path and os.path.isfile(fallback_path):
                path = fallback_path
                logger.info("Using fallback sound file: %s", fallback_path)
            else:
                logger.warning("Fallback sound file not found: %s", fallback_path)
                self._cached_sound_path = ""
                self._cached_sound_player = ""
                return

        self._cached_sound_path = path

        if sys.platform.startswith("win"):
            if path.lower().endswith(".wav") and winsound is not None:
                self._cached_sound_player = "winsound"
            else:
                self._cached_sound_player = which("ffplay") or which("mpv") or ""
        elif sys.platform == "darwin":
            self._cached_sound_player = which("afplay") or ""
        else:
            for name in ("paplay", "ffplay", "mpv", "play", "aplay"):
                exe = which(name)
                if exe:
                    if name == "aplay" and not path.lower().endswith(".wav"):
                        continue
                    self._cached_sound_player = exe
                    return
            self._cached_sound_player = ""

    def _play_pause_sound(self):
        """Play pause sound asynchronously using cached player."""
        if not self.pomodoro_sound_enabled:
            return

        sound_path = self._cached_sound_path
        player = self._cached_sound_player
        if not sound_path or not os.path.isfile(sound_path):
            self._preload_sound()
            sound_path = self._cached_sound_path
            player = self._cached_sound_player
        if not sound_path:
            logger.warning("Sound playback skipped: no valid sound file available")
            return

        def _worker():
            try:
                if sys.platform.startswith("win"):
                    if player == "winsound":
                        if winsound is None:
                            raise RuntimeError("winsound module not available")
                        winsound.PlaySound(sound_path, winsound.SND_FILENAME)
                        return
                    if player:
                        cmd = (
                            [player, "-nodisp", "-autoexit", sound_path]
                            if "ffplay" in player
                            else [player, "--no-video", sound_path]
                        )
                        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        return
                elif sys.platform == "darwin" and player:
                    subprocess.Popen([player, sound_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return
                elif player:
                    player_name = os.path.basename(player)
                    if player_name == "ffplay":
                        subprocess.Popen(
                            [player, "-nodisp", "-autoexit", sound_path],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                    elif player_name == "mpv":
                        subprocess.Popen(
                            [player, "--no-video", sound_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                        )
                    else:
                        subprocess.Popen([player, sound_path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return
                self.master.after(0, self.master.bell)
            except Exception as e:
                logger.warning("Sound playback failed: %s", e)

        threading.Thread(target=_worker, daemon=True).start()

    def _resolve_sound_path(self, configured_path: str) -> str:
        """Resolve relative sound paths against data directory for source and EXE mode.

        Phase 4.10: Im PyInstaller-Bundle (``sys._MEIPASS``) liegen die Assets
        in einem temporären Ordner. Wir suchen den ersten existierenden
        Kandidaten in dieser Reihenfolge:
        1. absoluter Pfad (unverändert)
        2. ``data/<rel>`` (Standardfall in der Source-Installation)
        3. ``<MEIPASS>/data/<rel>`` (PyInstaller --add-data data:data)
        4. ``<MEIPASS>/<rel>`` (PyInstaller --add-data sounds:sounds)
        Findet sich keiner, wird Variante 2 zurückgegeben (für sinnvolle
        Fehlermeldungen weiter oben).
        """
        candidate = (configured_path or "sounds/StartupSound.wav").strip().replace("\\", "/")
        if os.path.isabs(candidate):
            return candidate
        primary = os.path.join(PATH_TO_DATA, candidate)
        if os.path.isfile(primary):
            return primary
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            for variant in (os.path.join(meipass, "data", candidate), os.path.join(meipass, candidate)):
                if os.path.isfile(variant):
                    return variant
        return primary

    def update_duration(self):
        if self.db_conn:
            # Stille Getter: F5/»Neu laden« liest nur (keine Fehlermeldungen).
            project = self._get_project_silent()
            name = self._get_name_silent()
            if project and name:
                date_str = self._get_selected_date()
                # Erzwungen frisch rechnen, aber über den Cache routen, damit
                # der nächste Timer-Tick den Wert wiederverwendet.
                self._invalidate_duration_cache()
                duration = self._get_cached_daily_duration(project, name, date_str)
                logger.info(
                    "Tages-Dauer aktualisiert: user=%s, project=%s, date=%s, %.0f s",
                    name,
                    project,
                    date_str,
                    duration,
                )
                self.update_timer(duration)
                self._refresh_total_label(project, name)
                self.update_db_content()
                self._update_date_entry_visual()
                self._mark_clean()
            else:
                self.write("Projekt/Name fehlt — Anzeige nicht aktualisiert.", error=True)
                return None

    # ----- Input getters with validation -----
    def _active_project_combo(self):
        """Return the currently visible project combobox."""
        return self._mini_project_combo if self._mini_mode else self.project_entry

    def _set_project(self, value: str) -> None:
        """Setzt das Projektfeld programmatisch und hält ``_last_valid_project`` synchron.

        Ein leerer Wert ändert nichts — es wird nie ein Projektname erfunden.
        """
        value = (value or "").strip()
        if not value:
            return
        self.project_entry.set(value)
        self._last_valid_project = value

    def get_project(self):
        """Gewähltes Projekt (readonly-Liste → immer ein bestehender Eintrag)."""
        val = self._active_project_combo().get().strip()
        if not val:
            self.write("Projekt darf nicht leer sein.", error=True)
            return None
        return val

    def get_name(self):
        """Gewählter Benutzer (readonly-Liste → immer ein bestehender Eintrag)."""
        val = self.name_entry.get().strip()
        if not val:
            self.write("Name darf nicht leer sein.", error=True)
            return None
        # Defensiv (Wert kann programmatisch, z. B. aus der Config, kommen).
        # \w statt [A-Za-z]: Unicode-Buchstaben (Umlaute etc.) sind gültig —
        # Bestandsnutzer wie "Jörg" dürfen nicht ausgesperrt werden.
        if not NAME_PATTERN.match(val):
            self.write("Name darf nur Buchstaben, Zahlen, Leerzeichen, - und _ enthalten.", error=True)
            return None
        return val

    def get_date(self):
        val = self.date_entry.get().strip()
        if not val:
            self.write("Datum darf nicht leer sein.", error=True)
            return None
        # Validate format DD-MM-YYYY and semantic correctness
        try:
            datetime.strptime(val, UI_DATE_FORMAT)
        except ValueError:
            self.write(f"Ungültiges Datum: '{val}'. Erwartet: TT-MM-JJJJ", error=True)
            return None
        return val

    def _get_selected_date(self) -> str:
        """Return the date from the date entry field, or today if empty/invalid.

        Liefert immer die **normalisierte** Form DD-MM-YYYY (mit führenden
        Nullen): eine Eingabe wie ``1-7-2026`` parst zwar gültig, würde aber
        als String nirgends matchen (leerer Tag, Live-Anteil verschwindet).
        """
        val = self.date_entry.get().strip()
        if val:
            try:
                return datetime.strptime(val, UI_DATE_FORMAT).strftime(UI_DATE_FORMAT)
            except ValueError:
                pass
        return datetime.today().strftime(UI_DATE_FORMAT)

    def _is_viewing_today(self) -> bool:
        return self._get_selected_date() == datetime.today().strftime(UI_DATE_FORMAT)

    def _update_date_entry_visual(self):
        """Highlight date field: rot bei ungültiger Eingabe, gelb wenn nicht heute."""
        text = self.date_entry.get().strip()
        try:
            datetime.strptime(text, UI_DATE_FORMAT)
        except ValueError:
            self.date_entry.config(bg=self._date_entry_invalid_bg)
            return
        bg = self._date_entry_normal_bg if self._is_viewing_today() else self._date_entry_past_bg
        self.date_entry.config(bg=bg)

    def _step_date(self, delta_days: int):
        """Verschiebt das angezeigte Datum um ``delta_days`` Tage und lädt neu.

        Bei ungültiger aktueller Eingabe wird von heute ausgegangen.
        """
        # Notiz des AKTUELLEN Tages sichern, bevor das Datum (und damit der
        # Notiz-Kontext) wechselt.
        self._flush_pending_note()
        text = self.date_entry.get().strip()
        try:
            base = datetime.strptime(text, UI_DATE_FORMAT).date()
        except ValueError:
            base = datetime.today().date()
        new_date = base + timedelta(days=delta_days)
        self.date_entry.delete(0, END)
        self.date_entry.insert(0, new_date.strftime(UI_DATE_FORMAT))
        self._on_date_changed()

    def set_view_date(self, d) -> bool:
        """Setzt das Datumsfeld auf ``d`` und lädt über den regulären Pfad neu.

        Für die Wochen-Navigation (‹ ›): Tagesliste, Statusleiste und Notiz
        ziehen mit. Rückgabe: False, wenn das Feld schon ``d`` zeigte (dann
        passiert nichts).
        """
        text = d.strftime(UI_DATE_FORMAT)
        if self.date_entry.get().strip() == text:
            return False
        self._flush_pending_note()
        self.date_entry.delete(0, END)
        self.date_entry.insert(0, text)
        self._on_date_changed()
        return True

    def _jump_view_to_today(self):
        """Springt mit dem Datumsfeld auf heute (wie ``_step_date``, inkl. Notiz-Flush).

        Ein Session-Start wirkt immer auf den realen heutigen Tag — bliebe ein
        Vergangenheitsdatum in der Anzeige stehen, tickte der Timer sichtbar
        nicht mehr (``_is_viewing_today``-Gate) und die Liste zeigte den
        falschen Tag. Der eigentliche Daten-Reload läuft beim Aufrufer über
        ``_force_date_refresh``.
        """
        if self._is_viewing_today():
            return
        # Notiz des bisher angezeigten Tages sichern, bevor der Kontext wechselt.
        self._flush_pending_note()
        self.date_entry.delete(0, END)
        self.date_entry.insert(0, datetime.today().strftime(UI_DATE_FORMAT))
        self._update_add_event_button_visibility()
        self.write("Anzeige auf heute gesetzt — die Session läuft am realen Tag.")

    def _on_date_changed(self, _event=None):
        """Refresh list and duration when the date field changes (Return / focus out)."""
        key = self.date_entry.get().strip()
        if key == self._last_date_view_input_cache:
            self._update_date_entry_visual()
            self._update_add_event_button_visibility()
            return
        # Gültige, aber unnormalisierte Eingabe (z. B. 1-7-2026, 26.05.2026,
        # 26.5.) im Feld auf DD-MM-YYYY bringen, damit Anzeige und Vergleiche
        # zusammenpassen.
        parsed = parse_ui_date(key)
        if parsed is not None:
            normalized = parsed.strftime(UI_DATE_FORMAT)
            if normalized != key:
                self.date_entry.delete(0, END)
                self.date_entry.insert(0, normalized)
                key = normalized
            if key == self._last_date_view_input_cache:
                self._update_date_entry_visual()
                self._update_add_event_button_visibility()
                return
            # Sichtbare Wochenansicht auf die Woche des neuen Datums ziehen.
            if self._week_view_active:
                self.week_view.sync_to_date(parsed)
        # Wenn das gewählte Datum nicht heute ist, während eine Session läuft:
        # einmalig warnen — die laufende Session zählt weiter mit dem realen
        # Zeitstempel, die Anzeige zeigt aber den ausgewählten Tag.
        if any(self.session_active.values()) and not self._is_viewing_today_text(key):
            self.write(
                "Hinweis: Datum ≠ heute — laufende Session läuft mit Realzeit weiter.",
            )
        self._force_date_refresh()
        self._update_add_event_button_visibility()

    def _is_viewing_today_text(self, text: str) -> bool:
        try:
            return datetime.strptime(text, UI_DATE_FORMAT).date() == datetime.today().date()
        except ValueError:
            return True  # ungültige Eingabe nicht als Vergangenheit deuten

    def _update_add_event_button_visibility(self):
        """Zeigt den "+"-Button für heute und Vergangenheit (nur Zukunft nicht).

        Auch am selben Tag will man vergessene Einträge nachtragen können —
        der Überlappungs-Hinweis im Editor schützt vor Kollisionen mit einer
        laufenden Session.
        """
        try:
            date_text = self.date_entry.get().strip()
            d = datetime.strptime(date_text, UI_DATE_FORMAT).date()
            if d <= datetime.today().date():
                self.add_event_button.grid()
                return
        except (ValueError, AttributeError):
            pass
        self.add_event_button.grid_remove()

    # ----- Tolerante Zeiteingabe (gemeinsam für Nachtragen + Bearbeiten) -----
    TIME_INPUT_HINT = "z. B. 930, 9.30, 9-12:30 · Ende auch als Dauer: 1h30, 90m"

    def _build_time_fields(self, win, row: int, start_str: str, end_str: str, entry_cfg: dict, lbl_cfg: dict):
        """Start-/Ende-Felder mit Live-Vorschau.

        Beide Felder verstehen Uhrzeiten tolerant (``parse_clock``); ins
        Start-Feld darf eine ganze Spanne („9-12:30"), ins Ende-Feld eine
        Dauer („1h30", „90m", „+1:30"). Darunter zeigt eine Vorschau sofort,
        wie die Eingabe verstanden wird — Fehler erst beim Speichern zu
        melden war die Hauptursache für „Ungültige Uhrzeit"-Pingpong.

        Rückgabe: (start_var, end_var, start_entry, end_entry, resolve) mit
        ``resolve(day, need_start, need_end) -> (start_dt, stop_dt, crosses)``;
        wirft ValueError mit Nutzertext.
        """
        Label(win, text="Start:", **lbl_cfg).grid(row=row, column=0, padx=8, pady=4, sticky="w")
        start_var = StringVar(value=start_str)
        start_entry = Entry(win, textvariable=start_var, **entry_cfg, width=30)
        start_entry.grid(row=row, column=1, padx=8, pady=4, sticky="ew")
        Label(win, text="Ende oder Dauer:", **lbl_cfg).grid(row=row + 1, column=0, padx=8, pady=4, sticky="w")
        end_var = StringVar(value=end_str)
        end_entry = Entry(win, textvariable=end_var, **entry_cfg, width=30)
        end_entry.grid(row=row + 1, column=1, padx=8, pady=4, sticky="ew")
        preview = Label(win, text="", bg="#C0C0C0", fg="#404040", font=("MS Sans Serif", 9), anchor="w")
        preview.grid(row=row + 2, column=1, padx=8, pady=(0, 4), sticky="w")
        _ToolTip(start_entry, self.TIME_INPUT_HINT)
        _ToolTip(end_entry, self.TIME_INPUT_HINT)

        def resolve(day, need_start: bool = True, need_end: bool = True):
            s_raw, e_raw = start_var.get().strip(), end_var.get().strip()
            rng = parse_time_range(s_raw)
            if rng is not None:
                (sh, sm), (eh, em) = rng
                start_t, end_t, dur = (sh, sm), (eh, em), None
            else:
                start_t = parse_clock(s_raw) if s_raw else None
                if s_raw and start_t is None:
                    raise ValueError(f"Start »{s_raw}« nicht erkannt ({self.TIME_INPUT_HINT}).")
                # „12h30" ist eine Uhrzeit (wie im Startfeld), „1h30" eine Dauer:
                # zweistellige Stunden + Minuten ohne Einheit/Plus → Uhrzeit.
                looks_clock = bool(re.fullmatch(r"\s*\d{2}\s*h\s*\d{2}\s*", e_raw))
                dur = parse_duration_minutes(e_raw) if e_raw and not looks_clock else None
                end_t = None
                if e_raw and dur is None:
                    end_t = parse_clock(e_raw)
                    if end_t is None:
                        raise ValueError(f"Ende »{e_raw}« nicht erkannt ({self.TIME_INPUT_HINT}).")
            if start_t is None and need_start:
                raise ValueError("Bitte eine Startzeit angeben.")
            if end_t is None and dur is None and need_end:
                raise ValueError("Bitte Ende oder Dauer angeben.")
            base = datetime.combine(day, datetime.min.time())
            start_dt = base.replace(hour=start_t[0], minute=start_t[1]) if start_t else None
            stop_dt = None
            crosses = False
            if dur is not None:
                if start_dt is None:
                    raise ValueError("Eine Dauer braucht eine Startzeit.")
                stop_dt = start_dt + timedelta(minutes=dur)
                crosses = stop_dt.date() != start_dt.date()
            elif end_t is not None:
                stop_dt = base.replace(hour=end_t[0], minute=end_t[1])
                if start_dt is not None and stop_dt <= start_dt:
                    if stop_dt == start_dt:
                        raise ValueError("Start und Ende sind gleich.")
                    stop_dt += timedelta(days=1)
                    crosses = True
            return start_dt, stop_dt, crosses

        def _update_preview(*_a):
            try:
                st, en, crosses = resolve(datetime.today().date(), need_start=False, need_end=False)
            except ValueError as e:
                preview.config(text=str(e).split(" (")[0], fg="#B00020")
                return
            if st and en:
                mins = int(elapsed_seconds(st, en) // 60)
                extra = " (Ende am Folgetag)" if crosses else ""
                preview.config(
                    text=f"= {st:%H:%M}–{en:%H:%M} · {mins // 60}:{mins % 60:02d} h{extra}",
                    fg="#B58900" if crosses else "#006600",
                )
            elif st or en:
                preview.config(
                    text=f"→ {'Start ' + format(st, '%H:%M') if st else 'Ende ' + format(en, '%H:%M')}", fg="#404040"
                )
            else:
                preview.config(text="")

        def _split_range(_e=None):
            # „9-12:30" im Start-Feld → auf beide Felder verteilen.
            rng = parse_time_range(start_var.get())
            if rng is not None:
                (sh, sm), (eh, em) = rng
                start_var.set(f"{sh:02d}:{sm:02d}")
                end_var.set(f"{eh:02d}:{em:02d}")

        start_var.trace_add("write", _update_preview)
        end_var.trace_add("write", _update_preview)
        start_entry.bind("<FocusOut>", _split_range, add="+")
        _update_preview()
        return start_var, end_var, start_entry, end_entry, resolve

    def _overlap_confirm(self, win, user: str, day, start_dt, stop_dt, ignore_ids=None) -> bool:
        """Warnt (nicht blockierend) bei Überschneidung mit anderen Sessions des Benutzers.

        Prüft über ALLE Projekte — man kann nicht gleichzeitig an zwei Stellen
        arbeiten; doppelt gebuchte Zeit fiele sonst erst im Firmensystem auf.
        True = speichern.
        """
        try:
            lo, hi = _timestamp_window(day, day)
            sessions = self._pair_day_sessions(fetch_day_events(self.db_conn, lo, hi, user=user))
        except sqlite3.Error:
            logger.exception("Überschneidungs-Prüfung fehlgeschlagen — speichere ohne Warnung")
            return True
        hits = find_overlapping_sessions(sessions, start_dt, stop_dt, ignore_ids or set())
        if not hits:
            return True
        lines = []
        for h in hits[:4]:
            a = h["start_ts"].strftime("%H:%M") if h.get("start_ts") else "?"
            b = h["stop_ts"].strftime("%H:%M") if h.get("stop_ts") else "läuft"
            lines.append(f"  {a}–{b}  {h['project']}")
        return messagebox.askyesno(
            "Überschneidung",
            "Die Zeiten überschneiden sich mit:\n\n" + "\n".join(lines) + "\n\nTrotzdem speichern?",
            parent=win,
        )

    def _default_new_entry_times(self, day) -> tuple[str, str]:
        """Vorbelegung für „Zeit nachtragen": anschließend an den letzten Eintrag.

        Start = Ende der letzten Session dieses Tages (alle Projekte), sonst
        09:00. Ende = heute „jetzt" (auf 5 min abgerundet), sonst Start + 1 h
        bzw. 17:00 für einen leeren Tag.
        """
        name = self._get_name_silent()
        last = get_last_stop_on_day(self.db_conn, name, day) if name else None
        start = last or datetime.combine(day, datetime.min.time()).replace(hour=9)
        now = datetime.now()
        if day == now.date():
            end = now.replace(minute=now.minute - now.minute % 5, second=0, microsecond=0)
            if end <= start:
                end = start + timedelta(hours=1)
        elif last is None:
            end = start.replace(hour=17)
        else:
            end = start + timedelta(hours=1)
        if end.date() != start.date():
            end = start.replace(hour=23, minute=59)
        return start.strftime("%H:%M"), end.strftime("%H:%M")

    def add_manual_event(self, project: str | None = None):
        """Dialog „Zeit nachtragen": Start/Stop-Paar (+ Notiz) für das gewählte Datum.

        Es wird **nichts** in die Datenbank geschrieben, bevor der Nutzer auf
        "Speichern" klickt — "Abbrechen" legt keinen Eintrag an.
        """
        d = parse_ui_date(self.date_entry.get())
        if d is None:
            self.write("Ungültiges Datum für manuellen Eintrag.", error=True)
            return
        if d > datetime.today().date():
            self.write("Manueller Eintrag nicht für Zukunftsdaten.", error=True)
            return
        if not self.db_conn:
            self.write("Keine Datenbankverbindung.", error=True)
            return
        date_text = d.strftime(UI_DATE_FORMAT)

        win = Toplevel(self.master)
        win.title("Zeit nachtragen")
        win.configure(bg="#C0C0C0")
        # Unsichtbar aufbauen: _fit_and_center zeigt den Dialog erst fertig
        # zentriert — sonst blitzt er leer an der WM-Standardposition auf.
        win.withdraw()
        win.transient(self.master)

        lbl_cfg = {"bg": "#C0C0C0", "fg": "black", "font": ("MS Sans Serif", 10)}
        entry_cfg = {
            "font": ("MS Sans Serif", 10),
            "bg": "#FFFFFF",
            "fg": "black",
            "relief": "sunken",
            "borderwidth": 2,
        }

        Label(win, text="Datum:", **lbl_cfg).grid(row=0, column=0, padx=8, pady=4, sticky="w")
        Label(
            win,
            text=f"{date_text}  ({_WEEKDAYS_DE[d.weekday()]})",
            bg="#C0C0C0",
            fg="black",
            font=("MS Sans Serif", 10, "bold"),
        ).grid(row=0, column=1, padx=8, pady=4, sticky="w")

        Label(win, text="Projekt:", **lbl_cfg).grid(row=1, column=0, padx=8, pady=4, sticky="w")
        # readonly: nur bestehende, sichtbare Projekte (kein stilles Anlegen
        # beim Speichern); ein explizit übergebenes (ggf. ausgeblendetes)
        # Projekt bleibt wählbar.
        proj_combo = Combobox(win, font=("MS Sans Serif", 10), width=28, state="readonly")
        choices = list(self._cached_projects)
        preset = project or self._get_project_silent() or ""
        if preset and preset not in choices:
            if preset in get_all_projects(self.db_conn, include_archived=True):
                choices.append(preset)
            else:
                preset = ""
        proj_combo["values"] = choices
        proj_combo.set(preset or (choices[0] if choices else ""))
        proj_combo.grid(row=1, column=1, padx=8, pady=4, sticky="ew")

        start_def, end_def = self._default_new_entry_times(d)
        start_var, _end_var, start_entry, _end_entry, resolve = self._build_time_fields(
            win, 2, start_def, end_def, entry_cfg, lbl_cfg
        )

        # Notiz gleich mit erfassen — Nachtragen und Buchungstext gehören im
        # Abgleich-Workflow zusammen. Vorbelegt mit der bestehenden Notiz
        # dieses Projekt-Tages; bei Projektwechsel nachgeladen, solange nicht
        # selbst getippt wurde.
        Label(win, text="Notiz:", **lbl_cfg).grid(row=5, column=0, padx=8, pady=4, sticky="nw")
        note_edit = Text(win, height=2, wrap="word", **entry_cfg, width=30)
        note_edit.grid(row=5, column=1, padx=8, pady=4, sticky="ew")
        note_state = {"loaded": ""}

        def _load_dialog_note(_e=None):
            current = note_edit.get("1.0", "end-1c")
            if current.strip() and current != note_state["loaded"]:
                return  # selbst getippt — nicht überschreiben
            name = self._get_name_silent()
            proj = proj_combo.get().strip()
            meta = get_daily_meta(self.db_conn, name, proj, d.strftime(DATE_FORMAT)) if name and proj else {}
            note_state["loaded"] = meta.get("note", "") if meta else ""
            note_edit.delete("1.0", END)
            note_edit.insert("1.0", note_state["loaded"])

        proj_combo.bind("<<ComboboxSelected>>", _load_dialog_note)
        bind_type_ahead(proj_combo, _load_dialog_note)
        note_edit.bind("<Return>", lambda _e: "break")
        _load_dialog_note()

        win.grid_columnconfigure(1, weight=1)

        btn_cfg = {"bg": "#D4D0C8", "fg": "black", "font": ("MS Sans Serif", 10), "relief": "raised", "borderwidth": 2}
        btn_frame = Frame(win, bg="#C0C0C0")
        btn_frame.grid(row=6, column=0, columnspan=2, pady=12)

        def _save():
            project_name = proj_combo.get().strip()
            if not project_name:
                messagebox.showwarning("Fehler", "Bitte ein Projekt wählen.", parent=win)
                return
            name = self._get_name_silent()
            if not name:
                messagebox.showwarning("Fehler", "Name muss gesetzt sein.", parent=win)
                return
            try:
                start_ts, stop_ts, crosses = resolve(d)
            except ValueError as e:
                messagebox.showwarning("Zeit prüfen", str(e), parent=win)
                return
            if crosses and not messagebox.askyesno(
                "Ende am Folgetag", "Das Ende liegt nach Mitternacht (Folgetag). So speichern?", parent=win
            ):
                return
            if stop_ts > datetime.now() + timedelta(minutes=1):
                messagebox.showwarning("Fehler", "Das Ende liegt in der Zukunft.", parent=win)
                return
            if not self._overlap_confirm(win, name, d, start_ts, stop_ts):
                return

            # Erst jetzt — nach "Speichern" — wird in die DB geschrieben.
            from db_helper import log_event

            ok_start = log_event(self.db_conn, project_name, name, "start", timestamp=start_ts)
            ok_stop = log_event(self.db_conn, project_name, name, "stop", timestamp=stop_ts)
            if not (ok_start and ok_stop):
                messagebox.showerror("Fehler", "Eintrag konnte nicht angelegt werden.", parent=win)
                return
            new_note = clamp_note(note_edit.get("1.0", "end-1c"))
            if new_note != clamp_note(note_state["loaded"]):
                set_daily_note(self.db_conn, name, project_name, d.strftime(DATE_FORMAT), new_note)

            self.write(f"Eintrag angelegt: {date_text} {start_ts:%H:%M}–{stop_ts:%H:%M} (Projekt {project_name}).")
            self._combobox_dirty = True
            self._refresh_comboboxes()
            self._force_date_refresh()
            win.destroy()

        Button(btn_frame, text="Speichern", command=_save, **btn_cfg).pack(side="left", padx=5)
        Button(btn_frame, text="Abbrechen", command=win.destroy, **btn_cfg).pack(side="left", padx=5)

        # Esc = Abbrechen (legt nichts an), Return = Speichern — außer der
        # Fokus liegt auf einem Button: dann gewinnt der fokussierte Button.
        win.bind("<Escape>", lambda _e: win.destroy())
        win.bind("<Return>", lambda e: self._on_dialog_return(e, _save))
        # NACH dem Inhaltsaufbau: Größe an Inhalt anpassen + zentrieren.
        self._fit_and_center(win, min_w=460)
        start_entry.focus_set()
        start_entry.select_range(0, END)

    # ------------------------------------------------------------------
    # Wochen-Kachel (alternative Ansicht zur Timer-Kachel) — Logik lebt in
    # week_view.WeekView; hier nur dünne Delegates für bestehende Call-Sites.
    # ------------------------------------------------------------------
    _TILE_HEIGHT_TIMER = 140

    def _build_week_frame(self) -> None:
        """Baut die Wochen-Kachel im Listbox-Bereich auf (initial verborgen)."""
        self.week_view = WeekView(self, self.db_content_frame)

    @property
    def _week_view_active(self) -> bool:
        week_view = getattr(self, "week_view", None)
        return bool(week_view and week_view.active)

    def _show_week_view(self, mode: str = "week") -> None:
        """Wochen-Kachel über der Tagesliste zeigen (``mode``: "week"/"month")."""
        self.toggle_view_button.configure(text="‹ Tag", command=self._show_day_view)
        self.toggle_view_button.lift()
        self.week_view.set_mode(mode, refresh=False)
        # Woche/Monat des gewählten Datums zeigen, nicht stur die aktuelle.
        d = parse_ui_date(self.date_entry.get())
        if d is not None:
            self.week_view.sync_to_date(d)
        self.week_view.show()

    def _show_month_view(self) -> None:
        self._show_week_view(mode="month")

    def _show_day_view(self) -> None:
        """Zurück zur Tagesliste (die Wochen-Kachel überdeckt sie, nicht den Timer)."""
        self.week_view.hide()
        self.toggle_view_button.configure(text="Woche ›", command=self._show_week_view)
        self.toggle_view_button.lift()

    _show_timer_view = _show_day_view  # alter Name (vor v2.6)

    def _refresh_week_view(self) -> None:
        week_view = getattr(self, "week_view", None)
        if week_view:
            week_view.refresh()

    def _force_date_refresh(self):
        """Unconditionally refresh list, timer and totals from DB for the selected date."""
        self._last_date_view_input_cache = self.date_entry.get().strip()
        # Daten könnten sich geändert haben (Edit/Delete/Add/Start/Stop) → Cache verwerfen.
        self._invalidate_duration_cache()
        if self._closing:
            self._update_date_entry_visual()
            return
        self.update_db_content()
        self._refresh_duration_display()
        self._update_date_entry_visual()
        # "+"-Button mitziehen: _force_date_refresh läuft auch ohne
        # _on_date_changed (z. B. Sprung auf den jüngsten Datentag nach
        # _activate_database) — die Sichtbarkeit darf nicht veralten.
        self._update_add_event_button_visibility()
        # Notiz für das (ggf. geänderte) Datum + Projekt nachladen — vorher
        # Getipptes sichern (zeitgesteuerte Refreshes, z. B. nach Pomodoro-
        # Pausenbeginn, hätten es sonst überschrieben). Der Flush speichert
        # unter dem GELADENEN Schlüssel, ist also immer richtig adressiert.
        self._flush_pending_note()
        self._load_note()
        # Wochen-Kachel mitziehen, falls sie gerade sichtbar ist.
        if self._week_view_active:
            self._refresh_week_view()
        self._mark_clean()

    # ----- Sync indicator (dirty/clean) -----

    def _get_cached_daily_duration(self, project: str, name: str, view_date: str) -> float:
        """Tagesdauer (gespeicherte Sessions, ohne Live-Anteil) — gecacht.

        Vermeidet einen DB-Scan pro Sekunde im Timer-Loop. Der Cache wird über
        ``_invalidate_duration_cache`` (bei DB-Änderungen/Refresh) verworfen und
        zusätzlich beim Wechsel von Name/Projekt/Datum automatisch neu berechnet.
        """
        key = (name, project, view_date)
        if key != self._daily_dur_cache_key:
            self._daily_dur_cache_val = (
                calculate_daily_duration(project=project, name=name, date=view_date, conn=self.db_conn)
                if self.db_conn
                else 0.0
            )
            self._daily_dur_cache_key = key
        return self._daily_dur_cache_val

    def _invalidate_duration_cache(self):
        """Erzwingt Neuberechnung aller gecachten Dauerwerte beim nächsten Tick."""
        self._daily_dur_cache_key = None
        self._total_cache_key = None
        self._break_cache_key = None
        self._tile_week_cache_key = None

    def _mark_dirty(self):
        """Signal that the DB changed and the display may be stale."""
        self._invalidate_duration_cache()
        if not self._db_dirty:
            self._db_dirty = True
            self._db_dirty_since = time.time()
            self._sync_canvas.itemconfig(self._sync_dot, fill="#DDAA00", outline="#AA7700")

    def _mark_clean(self):
        """Signal that the display is in sync with the DB."""
        self._db_dirty = False
        self._db_dirty_since = 0.0
        self._sync_canvas.itemconfig(self._sync_dot, fill="#00AA00", outline="#006600")

    def _refresh_duration_display(self) -> None:
        """Recalculate timer and totals from DB for the selected date (no validation popups)."""
        if not self.db_conn:
            return
        project = self._get_project_silent()
        name = self._get_name_silent()
        if not project or not name:
            # Tag/KW-Zeile braucht nur den Benutzer — nicht veralten lassen.
            self._refresh_total_label(project, name)
            return
        date_str = self._get_selected_date()
        # Über den Cache routen: der frisch berechnete Wert steht damit auch
        # dem nächsten Timer-Tick zur Verfügung (kein doppelter Scan).
        duration = self._get_cached_daily_duration(project, name, date_str)
        self.update_timer(duration)
        self._refresh_total_label(project, name)

    def set_today_date(self):
        """Sets the date entry to today's date."""
        self._flush_pending_note()
        self._last_date_view_input_cache = None
        self.date_entry.delete(0, END)
        self.date_entry.insert(0, str(datetime.today().strftime(UI_DATE_FORMAT)))
        self._on_date_changed()

    def clear_console(self):
        """Clears the console text widget."""
        self.console.configure(state="normal")
        self.console.delete(1.0, END)
        self.console.configure(state="disabled")

    def _toggle_console_collapsed(self):
        """Klappt die Konsole ein/aus; Zustand wird in der Config gemerkt."""
        self._console_collapsed = not self._console_collapsed
        self.config["console_collapsed"] = self._console_collapsed
        try:
            save_config(self.config)
        except OSError as e:
            logger.warning("Konsolen-Zustand konnte nicht gespeichert werden: %s", e)
        self._apply_console_collapsed()

    def _apply_console_collapsed(self):
        """Wendet den Einklapp-Zustand an (Text + Scrollbar + Buttons, Zeilen-Gewicht)."""
        if self._console_collapsed:
            self.console.grid_remove()
            self.scrollbar.grid_remove()
            self.clear_button.pack_forget()
            self.copy_console_button.pack_forget()
            self.console_toggle_button.config(text="▸ Konsole")
            # Freiwerdenden Platz der Tagesliste geben.
            self.frame.grid_rowconfigure(4, weight=0)
        else:
            self.console.grid()
            self.scrollbar.grid()
            self.clear_button.pack(side="right", padx=2, pady=1)
            self.copy_console_button.pack(side="right", padx=2, pady=1)
            self.console_toggle_button.config(text="▾ Konsole")
            self.frame.grid_rowconfigure(4, weight=1)

    def _flag_error_feedback(self, message: str) -> None:
        """Macht einen Konsolen-Fehler auch außerhalb der Konsole sichtbar.

        - Eingeklappte Konsole klappt auf (bewusst OHNE die gespeicherte
          Präferenz zu überschreiben — ein Fehler soll die Nutzerwahl nicht
          dauerhaft ändern).
        - Statusleiste zeigt die Meldung rot; nach 10 s räumt sie sich selbst.
        Fehler hier dürfen den eigentlichen Konsolen-Write nie mitreißen.
        """
        try:
            if self._console_collapsed:
                self._console_collapsed = False
                self._apply_console_collapsed()
            text = " ".join(message.split())
            if len(text) > 80:
                text = text[:77] + "..."
            self._status_error_label.config(text=text)
            if self._status_error_after_id is not None:
                self.master.after_cancel(self._status_error_after_id)
            self._status_error_after_id = self.master.after(10000, self._clear_status_error)
        except Exception:  # noqa: BLE001 — Feedback ist Best-Effort
            pass

    def _flash_status(self, message: str, undo=None, ms: int = 12000, action=None) -> None:
        """Zeigt eine Info in der Statusleiste — optional mit „Rückgängig".

        ``undo``: Callable, das die Aktion zurücknimmt; bleibt bis zur
        nächsten rückgängig machbaren Aktion über Strg+Z erreichbar, der
        Link in der Statusleiste verschwindet nach ``ms``. Die Meldung geht
        zusätzlich in die Konsole (Protokoll).
        """
        self.write(message)
        # Undo gilt nur für die zuletzt gemeldete Aktion, nur für dieselbe
        # DB-Verbindung und verfällt mit dem Statusleisten-Link.
        self._undo_action = (message, undo, self.db_conn) if undo is not None else None
        self._status_action = action if undo is None else None
        try:
            text = " ".join(message.split())
            if len(text) > 70:
                text = text[:67] + "..."
            self._status_info_label.config(text=text)
            if undo is not None:
                link = "Rückgängig (Strg+Z)"
            else:
                link = action[0] if action else ""
            self._status_undo_link.config(text=link)
            if self._status_info_after_id is not None:
                self.master.after_cancel(self._status_info_after_id)
            self._status_info_after_id = self.master.after(ms, self._clear_status_info)
        except Exception:  # noqa: BLE001 — Feedback ist Best-Effort
            pass

    def _clear_status_info(self) -> None:
        self._status_info_after_id = None
        self._undo_action = None
        self._status_action = None
        with contextlib.suppress(Exception):
            self._status_info_label.config(text="")
            self._status_undo_link.config(text="")

    def _undo_last(self) -> None:
        """Strg+Z / Menü / Statusleisten-Link: letzte Aktion zurücknehmen."""
        action = self._undo_action
        if action is None or action[2] is not self.db_conn:
            self._undo_action = None
            self._flash_status("Nichts rückgängig zu machen.", ms=4000)
            return
        self._undo_action = None
        label, fn, _conn = action
        # Getippte Notiz zuerst sichern — der Link nimmt keinen Fokus, ein
        # Undo-Rename verschöbe ihren Schlüssel sonst ins Leere.
        self._flush_pending_note()
        try:
            ok = fn()
        except Exception:  # noqa: BLE001 — Undo darf die App nie reißen
            logger.exception("Undo fehlgeschlagen: %s", label)
            ok = False
        if ok is False:
            self.write("Rückgängig machen fehlgeschlagen.", error=True)
            return
        self._combobox_dirty = True
        self._refresh_comboboxes()
        self._force_date_refresh()
        self._flash_status("Rückgängig gemacht.", ms=5000)

    def _clear_status_error(self):
        """Räumt die rote Fehlermeldung aus der Statusleiste."""
        self._status_error_after_id = None
        with contextlib.suppress(Exception):
            self._status_error_label.config(text="")

    def _copy_text_widget(self, text_widget):
        """Copies the full content of a Text widget to the system clipboard."""
        content = text_widget.get("1.0", END).strip()
        self.master.clipboard_clear()
        self.master.clipboard_append(content)

    def _copy_console(self):
        """Copies the main console content to the clipboard."""
        self._copy_text_widget(self.console)

    def _fallback_write(self, message, error=False):
        """Writes to real stdout/stderr when GUI is unavailable."""
        stream = sys.__stderr__ if error else sys.__stdout__
        if stream is not None:
            stream.write(message + "\n")
            stream.flush()

    def flush(self):
        """Support file-like API for redirected stdout/stderr."""
        try:
            sys.__stdout__.flush()
            sys.__stderr__.flush()
        except Exception:
            pass

    def write(self, message, error=False):
        """Writes a message to the console with a timestamp."""
        if threading.current_thread() is not self._ui_thread:
            try:
                if self.master.winfo_exists():
                    self.master.after(0, lambda: self.write(message, error))
                else:
                    self._fallback_write(message, error=error)
            except Exception:
                self._fallback_write(message, error=error)
            return

        try:
            if not self.console.winfo_exists():
                self._fallback_write(message, error=error)
                return
        except Exception:
            self._fallback_write(message, error=error)
            return

        timestamp = time.strftime("%d-%m-%Y %H:%M:%S")
        raw_message = message  # für die Statusleiste ohne Zeitstempel-Präfix
        if message.strip():
            message = f"[{timestamp}] {message}"
        try:
            self.console.configure(state="normal")
            if error:
                self.console.insert(END, message, "error")
                self.console.tag_config("error", foreground="red")
            else:
                self.console.insert(END, message)
            # Zeilen-Limit: über einen langen Arbeitstag würde die Konsole
            # sonst unbegrenzt wachsen (Speicher + Render-Kosten).
            line_count = int(self.console.index("end-1c").split(".")[0])
            if line_count > CONSOLE_MAX_LINES:
                self.console.delete("1.0", f"{line_count - CONSOLE_MAX_LINES + 1}.0")
            self.console.configure(state="disabled")
            self.console.see(END)
        except Exception:
            self._fallback_write(message, error=error)
        if error:
            # Zusätzlich rot in der Statusleiste + Konsole aufklappen — die
            # Konsole allein kann eingeklappt sein, der Fehler bliebe unsichtbar.
            self._flag_error_feedback(raw_message)

    def _save_config_safe(self, config: dict) -> bool:
        """Speichert die Config; OSError (z. B. volle Platte) landet sichtbar in der Konsole.

        ``save_config`` schreibt via tmp+rename — schlägt das fehl, darf der
        aufrufende Tk-Callback nicht mit Traceback sterben und der Nutzer muss
        es erfahren (die Einstellung wäre beim nächsten Start sonst still weg).
        """
        try:
            save_config(config)
            return True
        except OSError as e:
            logger.error("Konfiguration konnte nicht gespeichert werden: %s", e)
            self.write(f"Konfiguration konnte nicht gespeichert werden: {e}", error=True)
            return False

    def _report_stale_sessions(self, stale_count: int, last_seen: datetime | None) -> None:
        """Macht das Aufräumen verwaister Sessions in der App-Konsole sichtbar.

        Nur ins Logfile zu schreiben hieße: der Nutzer erfährt nie, dass (und
        bis wann) eine unsauber beendete Session automatisch geschlossen wurde.
        """
        if not stale_count:
            return
        if last_seen is not None:
            ende = f"Ende: letzter Heartbeat {last_seen.strftime('%d-%m-%Y %H:%M:%S')}"
        else:
            ende = "Ende = Start (Null-Dauer, kein Heartbeat vorhanden)"
        self.write(
            f"{stale_count} verwaiste Session(s) nach unsauberem Beenden geschlossen — {ende}.",
            error=True,
        )

    def _confirm_create_missing_db(self, path: str) -> bool:
        """Rückfrage beim App-Start, ob eine fehlende konfigurierte DB neu angelegt werden soll."""
        return messagebox.askyesno(
            "Datenbank nicht gefunden",
            f"Die konfigurierte Datenbank existiert nicht:\n{path}\n\n"
            "Neu anlegen?\n\n"
            "„Nein“ startet ohne Datenbank — z. B. wenn das Laufwerk noch nicht "
            "eingebunden ist, erst den Pfad prüfen und die Datenbank in den "
            "Einstellungen laden.",
            parent=self.master,
        )

    def _open_database(self, path: str) -> bool:
        """Schließt die aktuelle DB-Verbindung und öffnet ``path`` (inkl. Schema/Migration).

        Setzt ``self._db_path`` und ``self.db_conn``. Gibt True bei Erfolg zurück.
        """
        # Undo-Aktionen beziehen sich auf die alte DB.
        self._undo_action = None
        # Die Übertragen-Ansicht zeigt Zeilen der alten DB — Häkchen dort
        # würden sonst in die neue DB geschrieben.
        if self._transfer_dialog is not None:
            with contextlib.suppress(Exception):
                self._transfer_dialog.win.destroy()
            self._transfer_dialog = None
        try:
            if self.db_conn:
                self.db_conn.close()
            self._db_path = path
            self.db_conn = create_connection(path)
            if self.db_conn:
                create_main_table(self.db_conn)
                create_events_table(self.db_conn)
                create_break_events_table(self.db_conn)
                migrate_legacy_user_tables(self.db_conn)
                migrate_projects_to_table(self.db_conn)
                migrate_repair_dates(self.db_conn)
                # Gleiches Aufräumen wie beim App-Start: verwaiste Sessions/
                # Pausen der neu geladenen DB schließen.
                last_seen = read_heartbeat(self.db_conn)
                self._report_stale_sessions(close_stale_sessions(self.db_conn), last_seen)
                close_stale_breaks(self.db_conn)
            return self.db_conn is not None
        except Exception as e:  # noqa: BLE001
            logger.exception("Fehler beim DB-Wechsel: %s", e)
            self.write(f"Fehler beim DB-Wechsel: {e}", error=True)
            return False

    def _jump_to_latest_data_date(self, name: str | None = None) -> None:
        """Setzt das Datumsfeld auf den jüngsten Tag mit Events (für ``name``)."""
        if not self.db_conn:
            return
        try:
            cur = self.db_conn.cursor()
            if name:
                cur.execute(
                    "SELECT e.date FROM events e JOIN users u ON u.id = e.user_id "
                    "WHERE u.name = ? ORDER BY e.timestamp DESC LIMIT 1",
                    (name,),
                )
            else:
                cur.execute("SELECT date FROM events ORDER BY timestamp DESC LIMIT 1")
            row = cur.fetchone()
        except Exception as e:  # noqa: BLE001
            logger.debug("jump_to_latest_data_date: %s", e)
            return
        if row and row[0]:
            self.date_entry.delete(0, END)
            self.date_entry.insert(0, row[0])

    def _activate_database(self, path: str, win=None, on_success=None) -> None:
        """Wechselt sofort zur Datenbank ``path`` (One-Click »Laden« aus den Einstellungen).

        Öffnet die DB, speichert den Pfad in der Config, lädt Comboboxen neu
        und springt auf den jüngsten Tag mit Daten. ``win`` dient nur als
        Dialog-Parent und wird bewusst NICHT geschlossen — andere, noch nicht
        gespeicherte Einstellungs-Felder blieben sonst nicht stehen.
        ``on_success`` zieht nach dem Wechsel die Anzeige des Aufrufers nach
        (z. B. DB-Combobox der Einstellungen).
        """
        parent = win or self.master
        # Getippte Notiz noch in der ALTEN Datenbank sichern, bevor die
        # Verbindung gewechselt und das Notizfeld neu geladen wird.
        self._flush_pending_note()
        path = (path or "").strip()
        if not path or not os.path.isfile(path):
            messagebox.showwarning("Keine Datenbank", "Bitte eine vorhandene .db-Datei auswählen.", parent=parent)
            return
        if any(self.session_active.values()):
            messagebox.showwarning(
                "Session aktiv", "Datenbank kann nicht gewechselt werden, solange eine Session läuft.", parent=parent
            )
            return
        # Auch während einer manuellen Pause blocken: Resume nach dem Wechsel
        # würde die Session in der NEUEN DB fortsetzen (Break/Session über zwei
        # Datenbanken zerrissen).
        if self._break_active:
            messagebox.showwarning(
                "Pause aktiv", "Datenbank kann nicht gewechselt werden, solange eine Pause läuft.", parent=parent
            )
            return
        if os.path.abspath(path) != os.path.abspath(self._db_path) and not self._open_database(path):
            messagebox.showerror("Fehler", "Datenbank konnte nicht geladen werden.", parent=parent)
            return
        self.config["database_path"] = path
        self._save_config_safe(self.config)
        self._combobox_dirty = True
        # Nur Bestehendes der neuen DB wählen (fehlt der Standard dort → erster).
        self._select_defaults()
        self._jump_to_latest_data_date(self.name_entry.get().strip())
        self._force_date_refresh()
        self.write(f"Datenbank geladen: {path}")
        if on_success is not None:
            on_success()

    def _pair_day_sessions(self, events) -> list[dict]:
        """Paart Start/Stop-Events je (user, project) zu Sessions.

        ``events``: Liste von (id, user, project, event_type, timestamp_str),
        zeitlich sortiert. Liefert Session-Dicts mit start/stop-Event-IDs,
        geparsten Zeitstempeln und Dauer; chronologisch nach Startzeit sortiert.
        Offene Sessions (Start ohne Stop) haben ``stop_id=None``; verwaiste Stops
        ``start_id=None``.

        Paarung per **FIFO-Queue** je (user, project): Jeder Stop paart mit dem
        frühesten noch offenen Start. Überschneiden sich zwei Sessions desselben
        Projekts (z. B. ``start 09, start 10, stop 11, stop 12``), entstehen so
        zwei *geschlossene* Sessions (09→11, 10→12) statt eines fälschlich
        „offenen" Starts plus verwaistem Stop. Nur echte Unbalance (mehr Starts
        als Stops) hinterlässt offene Sessions am Ende.
        """
        from collections import defaultdict, deque

        by_key: dict[tuple, list] = defaultdict(list)
        for ev_id, user, project, etype, ts_str in events:
            try:
                ts = datetime.strptime(ts_str, TIMESTAMP_FORMAT)
            except (ValueError, TypeError):
                continue
            by_key[(user, project)].append((ev_id, etype, ts))

        sessions: list[dict] = []

        def _emit(user, project, start, stop):
            s_ts = start[2] if start else None
            e_ts = stop[2] if stop else None
            dur_h = elapsed_seconds(s_ts, e_ts) / 3600.0 if (s_ts and e_ts) else None
            sessions.append(
                {
                    "user": user,
                    "project": project,
                    "start_id": start[0] if start else None,
                    "stop_id": stop[0] if stop else None,
                    "start_ts": s_ts,
                    "stop_ts": e_ts,
                    "dur_h": dur_h,
                    "sort_ts": s_ts or e_ts,
                }
            )

        for (user, project), evs in by_key.items():
            # Bei gleichem Zeitstempel muss ``start`` vor ``stop`` kommen (sonst
            # entstünden je nach DB-Reihenfolge ein verwaister Stop + offener
            # Start statt eines Null-Dauer-Paares). id als letzter Tiebreak macht
            # die Reihenfolge deterministisch.
            evs.sort(key=lambda t: (t[2], 0 if t[1] == "start" else 1, t[0]))
            pending_starts: deque = deque()
            for ev in evs:
                etype = ev[1]
                if etype == "start":
                    pending_starts.append(ev)  # offene Starts sammeln (FIFO)
                elif etype == "stop":
                    if pending_starts:
                        # Stop paart mit dem frühesten offenen Start.
                        _emit(user, project, pending_starts.popleft(), ev)
                    else:
                        _emit(user, project, None, ev)  # verwaister Stop
            # Übrig gebliebene Starts (echte Unbalance) als offene Sessions.
            while pending_starts:
                _emit(user, project, pending_starts.popleft(), None)

        sessions.sort(key=lambda s: s["sort_ts"] or datetime.max)
        return sessions

    @staticmethod
    def _fmt_hours_hm(hours: float) -> str:
        """H:MM-Format — gemeinsame Implementierung in utils.fmt_hours_hm."""
        return fmt_hours_hm(hours)

    @staticmethod
    def _session_times_str(s: dict) -> tuple[str, str]:
        """(»HH:MM → HH:MM«-Text, Dauer-Text) für eine Session.

        Die Dauer wird als **H:MM** ausgegeben (echte Minuten, 60 min = 1 h) statt
        als Dezimalstunde — 55 min sind „0:55 h", nicht „0.92 h".
        """
        start = s["start_ts"].strftime("%H:%M") if s["start_ts"] else "..."
        stop = s["stop_ts"].strftime("%H:%M") if s["stop_ts"] else "..."
        if s["dur_h"] is None:
            return f"{start} → {stop}", "läuft"
        return f"{start} → {stop}", App._fmt_hours_hm(s["dur_h"])

    # ------------------------------------------------------------------
    # Tagesliste — Aufbau, Rendering und Kontextmenü leben in
    # day_list.DayListView; hier nur dünne Delegates/Properties für
    # bestehende Call-Sites, den Session-Editor und die Tests.
    # ------------------------------------------------------------------

    @property
    def day_list(self):
        """Text-Widget der Tagesliste (lebt in der DayListView)."""
        return self.day_list_view.widget

    @property
    def _line_sessions(self) -> dict[int, dict]:
        """Zeilennummer → Session (Klick-Auflösung der Tagesliste)."""
        return self.day_list_view._line_sessions

    @property
    def _tag_sessions(self) -> dict[str, dict]:
        """Session-Tag → Session (Klick-Auflösung der Tagesliste)."""
        return self.day_list_view._tag_sessions

    @property
    def _day_sessions(self) -> list[dict]:
        """Flache Session-Liste des Anzeigetags (Open-Start-Scan des Editors)."""
        return self.day_list_view._day_sessions

    def _day_list_bar_tag(self, project: str) -> str:
        """Delegate: Lazy-Tag für den Projekt-Farbbalken (▌) in Projektfarbe."""
        return self.day_list_view._bar_tag(project)

    def update_db_content(self):
        """Baut die Tagesliste (Text-Widget) aus der Datenbank neu auf."""
        self.day_list_view.refresh()

    def _event_session(self, event) -> dict | None:
        """Delegate: Session unter dem Mauszeiger; None auf Kopf-/Leerbereich."""
        return self.day_list_view._event_session(event)

    def _toggle_row_transferred(self, session: dict, transferred: bool) -> None:
        """Delegate: »übertragen«-Status einer Tageslisten-Zeile setzen."""
        self.day_list_view._toggle_row_transferred(session, transferred)

    def _edit_event(self, event=None, session=None):
        """Open the session editor for the double-clicked session row.

        Eine Session bündelt Start- und Stopp-Event. Der Dialog editiert Projekt,
        Datum, Start-/Endzeit, Notiz und Übertragen-Status in einem Rutsch.
        ``"break"`` unterdrückt die Wort-Selektion des Text-Widgets beim
        Doppelklick.
        """
        if session is None:
            if event is None:
                return None
            session = self._event_session(event)
        if not isinstance(session, dict):
            return "break"  # Kopf-/Notiz-/Limit-Zeile

        user = session["user"]
        project = session["project"]
        start_id = session.get("start_id")
        stop_id = session.get("stop_id")
        start_ts = session.get("start_ts")
        stop_ts = session.get("stop_ts")
        orig_iso = session.get("date_iso")
        if session.get("from_prev") and start_ts:
            # Mitternachts-Session vom Folgetag aus geöffnet: der Editor
            # arbeitet auf dem Starttag (Datumsfeld) — sonst wanderten Notiz/✓
            # des Folgetags beim Speichern fälschlich auf den Starttag.
            orig_iso = start_ts.strftime(DATE_FORMAT)

        # Laufende Session bestimmen. Wichtig: Seit das FIFO-Pairing mehrere
        # offene Zeilen je (user, project) liefern kann (verwaiste Starts), darf
        # NICHT jede offene Zeile als „live" gelten — sonst würde das Editieren
        # einer alten verwaisten Zeile den echten Timer abräumen. Live ist nur die
        # *neueste* offene Start-Zeile dieses (user, project), und nur wenn die
        # Session tatsächlich aktiv ist.
        open_starts = [
            s["start_ts"]
            for s in self._day_sessions
            if s.get("user") == user
            and s.get("project") == project
            and s.get("stop_id") is None
            and s.get("start_ts") is not None
        ]
        is_latest_open = bool(start_ts) and all(start_ts >= o for o in open_starts)
        is_live = stop_id is None and self.session_active.get((user, project), False) and is_latest_open
        if is_live and not messagebox.askyesno(
            "Aktive Session",
            "Diese Session läuft gerade (kein Stopp).\n\n"
            "Zeit, Datum und Projekt sind daher gesperrt — nur Notiz und\n"
            "Übertragen-Status lassen sich ändern. Zum Bearbeiten der Zeiten\n"
            "zuerst über den Stop-Button beenden.\n\nNotiz/Status jetzt bearbeiten?",
            parent=self.master,
        ):
            return "break"

        meta = (
            get_daily_meta(self.db_conn, user, project, orig_iso)
            if orig_iso
            else {
                "note": "",
                "transferred": False,
            }
        )
        initial_note = meta.get("note", "")
        initial_transferred = bool(meta.get("transferred"))

        date_default = start_ts or stop_ts
        date_str = date_default.strftime(UI_DATE_FORMAT) if date_default else self._get_selected_date()
        start_str = start_ts.strftime("%H:%M") if start_ts else ""
        stop_str = stop_ts.strftime("%H:%M") if stop_ts else ""

        win = Toplevel(self.master)
        win.title("Session bearbeiten")
        win.configure(bg="#C0C0C0")
        # Unsichtbar aufbauen: _fit_and_center zeigt den Dialog erst fertig
        # zentriert — sonst blitzt er leer an der WM-Standardposition auf.
        win.withdraw()
        win.transient(self.master)

        lbl_cfg = {"bg": "#C0C0C0", "fg": "black", "font": ("MS Sans Serif", 10)}
        entry_cfg = {
            "font": ("MS Sans Serif", 10),
            "bg": "#FFFFFF",
            "fg": "black",
            "relief": "sunken",
            "borderwidth": 2,
        }

        # Projekt
        Label(win, text="Projekt:", **lbl_cfg).grid(row=0, column=0, padx=8, pady=4, sticky="w")
        # readonly: Umhängen nur auf bestehende, sichtbare Projekte — plus das
        # eigene (ggf. ausgeblendete) Projekt der Session. Kein stilles Anlegen
        # über update_event → check_project.
        proj_combo = Combobox(win, font=("MS Sans Serif", 10), width=28, state="readonly")
        proj_combo["values"] = list(self._cached_projects) + ([project] if project not in self._cached_projects else [])
        proj_combo.set(project)
        proj_combo.grid(row=0, column=1, padx=8, pady=4, sticky="ew")
        bind_type_ahead(proj_combo, lambda: None)

        # Datum
        Label(win, text="Datum (TT-MM-JJJJ):", **lbl_cfg).grid(row=1, column=0, padx=8, pady=4, sticky="w")
        date_var = StringVar(value=date_str)
        date_entry_widget = Entry(win, textvariable=date_var, **entry_cfg, width=30)
        date_entry_widget.grid(row=1, column=1, padx=8, pady=4, sticky="ew")

        # Echte Live-Zeile: Zeit/Datum/Projekt sind gesperrt — der laufende Timer
        # darf nicht aus dem Editor heraus verschoben werden (sonst Desync/Geister-
        # Timer). Nur Notiz/Übertragen-Status bleiben editierbar; zum Ändern von
        # Zeiten zuerst über den Stop-Button beenden.
        if is_live:
            proj_combo.config(state="disabled")
            date_entry_widget.config(state="readonly")

        # Start/Ende tolerant (wie „Zeit nachtragen"). Fehlt der Start
        # (verwaister Stop) oder das Ende, kann es hier nachgetragen werden —
        # AUSSER die Session läuft gerade wirklich (Live-Timer): dann bleiben
        # die Felder readonly, der Editor mutiert nie den laufenden Timer.
        start_var, end_var, start_entry, end_entry, resolve_times = self._build_time_fields(
            win, 2, start_str, stop_str, entry_cfg, lbl_cfg
        )
        if is_live:
            start_entry.config(state="readonly")
            end_entry.config(state="readonly")
            _ToolTip(start_entry, "Laufende Session — Sitzung → »Laufende Sitzung korrigieren...«")
            _ToolTip(end_entry, "Laufende Session — zuerst über den Stop-Button beenden.")
        else:
            if start_id is None:
                _ToolTip(start_entry, "Kein Start vorhanden — Zeit eintragen, um einen Start nachzutragen.")
            if stop_id is None:
                _ToolTip(end_entry, "Kein Ende vorhanden — Zeit eintragen, um die Session abzuschließen.")

        # Notiz (je Projekt/Tag)
        Label(win, text="Notiz:", **lbl_cfg).grid(row=5, column=0, padx=8, pady=4, sticky="nw")
        # Gleiches Widget wie im Hauptfenster: 2-zeiliges, umbrechendes Text —
        # ein einzeiliges Entry versteckt längere Notizen.
        note_entry_edit = Text(win, height=2, wrap="word", **entry_cfg, width=30)
        note_entry_edit.insert("1.0", initial_note)
        note_entry_edit.grid(row=5, column=1, padx=8, pady=4, sticky="ew")
        note_entry_edit.bind("<Return>", lambda _e: "break")  # Enter fügt keinen Umbruch ein

        def _note_edit_newline(_e):
            # Wie das native tk::TextInsert: aktive Selektion ersetzen statt
            # den Umbruch nur an der Einfügemarke daneben einzufügen.
            if note_entry_edit.tag_ranges("sel"):
                note_entry_edit.delete("sel.first", "sel.last")
            note_entry_edit.insert("insert", "\n")
            return "break"

        # Shift+Enter = Umbruch, wie im Notizfeld des Hauptfensters.
        note_entry_edit.bind("<Shift-Return>", _note_edit_newline)
        _ToolTip(note_entry_edit, "Notiz für dieses Datum + Projekt (max. 44 Wörter) · Shift+Enter: Zeilenumbruch")

        # Übertragen-Status
        transferred_var = BooleanVar(value=initial_transferred)
        Checkbutton(
            win,
            text="ins Firmensystem übertragen",
            variable=transferred_var,
            bg="#C0C0C0",
            fg="black",
            selectcolor="#C0C0C0",
            activebackground="#C0C0C0",
            font=("MS Sans Serif", 10),
        ).grid(row=6, column=1, padx=8, pady=4, sticky="w")

        win.grid_columnconfigure(1, weight=1)

        btn_cfg = {"bg": "#D4D0C8", "fg": "black", "font": ("MS Sans Serif", 10), "relief": "raised", "borderwidth": 2}
        btn_frame = Frame(win, bg="#C0C0C0")
        btn_frame.grid(row=7, column=0, columnspan=2, pady=10)

        def _save():
            new_project = proj_combo.get().strip()
            if not new_project:
                messagebox.showwarning("Fehler", "Bitte ein Projekt wählen.", parent=win)
                return
            d_date = parse_ui_date(date_var.get())
            if d_date is None:
                messagebox.showwarning(
                    "Fehler", f"Ungültiges Datum: '{date_var.get()}'.\nErwartet z. B. 26.05.2026", parent=win
                )
                return
            d_part = datetime.combine(d_date, datetime.min.time())

            # Zeiten parsen. Ein leeres Feld ist nur erlaubt, wenn es noch KEIN
            # zugehöriges Event gibt (dann bleibt die Seite einfach offen); ist
            # ein Wert eingetragen, wo bisher kein Event war, wird er nachgetragen.
            try:
                start_dt, stop_dt, crosses = resolve_times(
                    d_date, need_start=start_id is not None, need_end=stop_id is not None
                )
            except ValueError as e:
                messagebox.showwarning("Zeit prüfen", str(e), parent=win)
                return
            if start_dt is None and stop_dt is None:
                messagebox.showwarning("Fehler", "Mindestens Start- oder Endzeit angeben.", parent=win)
                return
            if crosses and not messagebox.askyesno(
                "Endzeit vor Startzeit",
                "Endzeit liegt vor Startzeit — als Mitternachts-Session in den Folgetag speichern?",
                parent=win,
            ):
                # Nie still umdeuten: „Nein" bricht ohne Speichern ab (Schutz
                # gegen vertauschte Zeiten, sonst entstünde eine ~24-h-Session).
                return

            # Unveränderte HH:MM → Original-Zeitstempel inkl. Sekunden behalten;
            # sonst verschöbe jedes Speichern (z. B. nur Notiz geändert) die
            # Dauer still um bis zu ±59 s.
            if start_dt is not None and start_ts is not None and start_dt == start_ts.replace(second=0, microsecond=0):
                start_dt = start_ts
            if stop_dt is not None and stop_ts is not None and stop_dt == stop_ts.replace(second=0, microsecond=0):
                stop_dt = stop_ts

            # Doppel-Stop-Guard: Zeigte eine (veraltete) Ansicht die Session als
            # offen, obwohl in der DB längst ein Stop zum Start gehört, würde
            # log_stop unten ein ZWEITES Stop-Event anlegen. Daher vor dem
            # Nachtragen frisch aus der DB paaren und einen bereits vorhandenen
            # Stop aktualisieren statt neu einzufügen.
            eff_stop_id = stop_id
            if stop_id is None and stop_dt is not None and start_id is not None:
                try:
                    g_lo, g_hi = _timestamp_window(start_ts.date(), start_ts.date())
                    g_events = fetch_day_events(self.db_conn, g_lo, g_hi, user=user, project=project)
                    for gs in self._pair_day_sessions(g_events):
                        if gs["start_id"] == start_id:
                            eff_stop_id = gs["stop_id"]
                            break
                except Exception:
                    logger.exception("Doppel-Stop-Prüfung fehlgeschlagen")

            # Überschneidung mit anderen Sessions des Benutzers (alle Projekte)?
            # Warnen, aber auf Wunsch erlauben (robust gepaart via FIFO-Anzeige).
            own_ids = {i for i in (start_id, stop_id, eff_stop_id) if i is not None}
            if not self._overlap_confirm(win, user, d_part.date(), start_dt, stop_dt, own_ids):
                return

            # Schreiben: vorhandene Events aktualisieren, fehlende nachtragen.
            ok = True
            if start_id is not None:
                ok = update_event(self.db_conn, start_id, new_project, start_dt.strftime(TIMESTAMP_FORMAT)) and ok
            elif start_dt is not None:
                ok = log_start(project=new_project, name=user, timestamp=start_dt, conn=self.db_conn) and ok
            if eff_stop_id is not None:
                ok = update_event(self.db_conn, eff_stop_id, new_project, stop_dt.strftime(TIMESTAMP_FORMAT)) and ok
            elif stop_dt is not None:
                ok = log_stop(project=new_project, name=user, timestamp=stop_dt, conn=self.db_conn) and ok
            if not ok:
                messagebox.showerror("Fehler", "Session konnte nicht gespeichert werden.", parent=win)
                return

            # Notiz/✓ auf den (ggf. neuen) Projekt+Tag-Schlüssel schreiben.
            new_iso = d_part.strftime(DATE_FORMAT)
            new_note = clamp_note(note_entry_edit.get("1.0", "end-1c"))
            new_transferred = bool(transferred_var.get())
            today_iso = datetime.now().date().strftime(DATE_FORMAT)
            key_changed = (new_project != project) or (new_iso != orig_iso)
            if key_changed:
                # Session verschoben → Notiz/✓ wandern mit. Hat der Ziel-Tag
                # schon eine eigene Notiz/✓, wird NICHT überschrieben: Notizen
                # werden zusammengeführt, ein vorhandener ✓-Status bleibt.
                target = get_daily_meta(self.db_conn, user, new_project, new_iso)
                t_note = (target.get("note") or "").strip()
                if t_note and new_note and new_note not in t_note:
                    # Nicht kürzen: beide Notizen bleiben vollständig erhalten.
                    merged = f"{t_note}\n{new_note}"
                elif t_note:
                    merged = t_note
                else:
                    merged = new_note
                if merged != t_note:
                    set_daily_note(self.db_conn, user, new_project, new_iso, merged)
                if not t_note and not target.get("transferred"):
                    set_daily_transferred(self.db_conn, user, new_project, new_iso, new_transferred, today_iso)
            else:
                if new_note != initial_note:
                    set_daily_note(self.db_conn, user, new_project, new_iso, new_note)
                if new_transferred != initial_transferred:
                    set_daily_transferred(self.db_conn, user, new_project, new_iso, new_transferred, today_iso)

            # Plausi-Check (auf vorhandenem Event).
            check_id = eff_stop_id if eff_stop_id is not None else start_id
            if check_id is not None:
                okv, msg = validate_event_pair(self.db_conn, check_id)
                if not okv:
                    messagebox.showwarning("Plausibilität", f"Gespeichert, aber Reihenfolge prüfen:\n{msg}", parent=win)

            self.write("Session aktualisiert.")
            self._combobox_dirty = True
            self._refresh_comboboxes()
            self._force_date_refresh()
            win.destroy()

        def _delete():
            # Undo statt Rückfrage: sofort löschen, Statusleiste bietet
            # „Rückgängig" (Strg+Z) an.
            win.destroy()
            self._delete_session_with_undo(session)

        Button(btn_frame, text="Speichern", command=_save, **btn_cfg).pack(side="left", padx=5)
        Button(
            btn_frame,
            text="Löschen",
            command=_delete,
            bg="#D4D0C8",
            fg="#B00020",
            font=("MS Sans Serif", 10),
            relief="raised",
            borderwidth=2,
        ).pack(side="left", padx=5)
        Button(btn_frame, text="Abbrechen", command=win.destroy, **btn_cfg).pack(side="left", padx=5)

        win.bind("<Escape>", lambda _e: win.destroy())
        # Return = Speichern — außer der Fokus liegt auf einem Button
        # (Abbrechen/Löschen per Tab erreicht): dann gewinnt der Button.
        win.bind("<Return>", lambda e: self._on_dialog_return(e, _save))
        # NACH dem Inhaltsaufbau: Größe an Inhalt anpassen + zentrieren.
        self._fit_and_center(win, min_w=460)
        return "break"

    def _delete_session_with_undo(self, session: dict) -> None:
        """Löscht eine Session sofort und bietet „Rückgängig" an (kein Bestätigungsdialog)."""
        start_id, stop_id = session.get("start_id"), session.get("stop_id")
        user, project = session.get("user"), session.get("project")
        if stop_id is None and self.session_active.get((user, project), False):
            self.write("Laufende Session — bitte zuerst stoppen.", error=True)
            return
        backup = fetch_events_by_ids(self.db_conn, [start_id, stop_id])
        if not delete_session(self.db_conn, start_id, stop_id):
            self.write("Session konnte nicht gelöscht werden.", error=True)
            return
        times, dur = self._session_times_str(session)
        self._combobox_dirty = True
        self._refresh_comboboxes()
        self._force_date_refresh()
        self._flash_status(
            f"Session gelöscht: {project} {times} ({dur}).",
            undo=(lambda: restore_events(self.db_conn, backup)) if backup else None,
        )

    def _resume_session_from_row(self, session: dict) -> None:
        """„Weiter": dasselbe Projekt jetzt erneut starten (ein Klick statt Formular)."""
        project = session.get("project")
        if not project:
            return
        if self._break_active:
            self.write("Bitte zuerst die Pause beenden.", error=True)
            return
        if self.timer_running:
            if self._get_project_silent() == project:
                self.write(f"»{project}« läuft bereits.")
                return
            self._switch_running_project(self._get_project_silent(), project)
            return
        self._set_project(project)
        self._sync_mini_project_combo()
        self.start_session()

    def _adjust_running_session(self) -> None:
        """Startzeit einer laufenden Session korrigieren bzw. rückwirkend stoppen.

        Typisch: „Start vergessen, habe vor 15 min angefangen" oder „Stop
        vergessen, war um 17:30 fertig" (Tyme/Timing-Muster: −5/−15-Knöpfe,
        „an letzten Eintrag anschließen").
        """
        name, project = self._get_name_silent(), self._get_project_silent()
        if not (
            self.timer_running
            and not self._break_active
            and name
            and project
            and self.session_active.get((name, project))
        ):
            messagebox.showinfo(
                "Laufende Sitzung korrigieren",
                "Es läuft gerade keine Sitzung.\n\nVergangene Zeiten: Doppelklick auf den Eintrag in der Liste "
                "oder »+ Eintrag« zum Nachtragen.",
                parent=self.master,
            )
            return
        open_start = get_latest_open_start(self.db_conn, name, project)
        if open_start is None:
            self.write("Start der laufenden Session nicht gefunden.", error=True)
            return
        start_id, start_ts = open_start
        prev_stop = get_last_stop_on_day(self.db_conn, name, start_ts.date())
        if prev_stop is not None and prev_stop > start_ts:
            prev_stop = None

        win = Toplevel(self.master)
        win.title("Laufende Sitzung korrigieren")
        win.configure(bg="#C0C0C0")
        win.withdraw()
        win.transient(self.master)
        lbl_cfg = {"bg": "#C0C0C0", "fg": "black", "font": ("MS Sans Serif", 10)}
        entry_cfg = {
            "font": ("MS Sans Serif", 10),
            "bg": "#FFFFFF",
            "fg": "black",
            "relief": "sunken",
            "borderwidth": 2,
        }
        btn_cfg = {"bg": "#D4D0C8", "fg": "black", "font": ("MS Sans Serif", 10), "relief": "raised", "borderwidth": 2}
        small_btn = {**btn_cfg, "font": ("MS Sans Serif", 9), "padx": 4, "pady": 0}

        Label(win, text=f"Projekt: {project}", **lbl_cfg).grid(
            row=0, column=0, columnspan=2, padx=8, pady=(8, 4), sticky="w"
        )
        Label(win, text="Gestartet um:", **lbl_cfg).grid(row=1, column=0, padx=8, pady=4, sticky="w")
        start_var = StringVar(value=start_ts.strftime("%H:%M"))
        start_entry = Entry(win, textvariable=start_var, **entry_cfg, width=10)
        start_entry.grid(row=1, column=1, padx=8, pady=4, sticky="w")
        _ToolTip(start_entry, self.TIME_INPUT_HINT)

        nudges = Frame(win, bg="#C0C0C0")
        nudges.grid(row=2, column=1, padx=8, pady=(0, 6), sticky="w")

        def _nudge(minutes: int):
            hm = parse_clock(start_var.get()) or (start_ts.hour, start_ts.minute)
            base = datetime.combine(start_ts.date(), datetime.min.time()).replace(hour=hm[0], minute=hm[1])
            start_var.set((base + timedelta(minutes=minutes)).strftime("%H:%M"))

        for label, delta in (("-15", -15), ("-5", -5), ("+5", 5)):
            Button(nudges, text=label, command=lambda m=delta: _nudge(m), **small_btn).pack(side="left", padx=(0, 3))
        if prev_stop is not None:
            Button(
                nudges,
                text=f"an letzten Eintrag ({prev_stop:%H:%M})",
                command=lambda: start_var.set(prev_stop.strftime("%H:%M")),
                **small_btn,
            ).pack(side="left", padx=(6, 0))

        Label(win, text="Stoppen um:", **lbl_cfg).grid(row=3, column=0, padx=8, pady=4, sticky="w")
        stop_var = StringVar(value="")
        stop_entry = Entry(win, textvariable=stop_var, **entry_cfg, width=10)
        stop_entry.grid(row=3, column=1, padx=8, pady=4, sticky="w")
        Label(
            win,
            text="leer = läuft weiter · z. B. 17:30 für einen vergessenen Stopp",
            bg="#C0C0C0",
            fg="#404040",
            font=("MS Sans Serif", 8),
        ).grid(row=4, column=1, padx=8, sticky="w")

        def _save():
            # Während der Dialog offen war, können Pomodoro-Pause oder Idle-
            # Auto-Stop eingegriffen haben (der Grab hält after-Ticks nicht auf).
            current = get_latest_open_start(self.db_conn, name, project)
            if (
                not self.timer_running
                or self._break_active
                or not self.session_active.get((name, project))
                or current is None
                or current[0] != start_id
            ):
                messagebox.showinfo(
                    "Sitzung geändert",
                    "Die Sitzung wurde inzwischen pausiert oder gestoppt — bitte erneut öffnen.",
                    parent=win,
                )
                win.destroy()
                return
            hm = parse_clock(start_var.get())
            if hm is None:
                messagebox.showwarning("Zeit prüfen", f"Startzeit nicht erkannt ({self.TIME_INPUT_HINT}).", parent=win)
                return
            new_start = datetime.combine(start_ts.date(), datetime.min.time()).replace(hour=hm[0], minute=hm[1])
            now = datetime.now()
            if new_start > now:
                # z. B. 23:50 eingegeben, Session läuft seit 00:10 → Vortag gemeint.
                new_start -= timedelta(days=1)
            if new_start > now:
                messagebox.showwarning("Zeit prüfen", "Der Start liegt in der Zukunft.", parent=win)
                return
            stop_dt = None
            if stop_var.get().strip():
                shm = parse_clock(stop_var.get())
                if shm is None:
                    messagebox.showwarning(
                        "Zeit prüfen", f"Stoppzeit nicht erkannt ({self.TIME_INPUT_HINT}).", parent=win
                    )
                    return
                stop_dt = datetime.combine(new_start.date(), datetime.min.time()).replace(hour=shm[0], minute=shm[1])
                if stop_dt <= new_start:
                    stop_dt += timedelta(days=1)
                if stop_dt > now:
                    messagebox.showwarning("Zeit prüfen", "Die Stoppzeit liegt in der Zukunft.", parent=win)
                    return
            if not self._overlap_confirm(win, name, new_start.date(), new_start, stop_dt or now, {start_id}):
                return
            if new_start != start_ts:
                if not update_event(self.db_conn, start_id, project, new_start.strftime(TIMESTAMP_FORMAT)):
                    messagebox.showerror("Fehler", "Startzeit konnte nicht gespeichert werden.", parent=win)
                    return
                # Live-Anzeige mitziehen: elapsed = now - timer_start_time + gespeicherte Tagesdauer.
                shift = elapsed_seconds(start_ts, new_start)
                if self.timer_start_time:
                    self.timer_start_time += shift
                if self._session_started_ts:
                    self._session_started_ts += shift
                self._mark_dirty()
            win.destroy()
            if stop_dt is not None:
                self.stop_session(stop_timestamp=stop_dt)
                self._flash_status(f"Session {new_start:%H:%M}–{stop_dt:%H:%M} gestoppt.")
            else:
                self._force_date_refresh()
                if new_start != start_ts:
                    self._flash_status(f"Startzeit auf {new_start:%H:%M} korrigiert.")

        bf = Frame(win, bg="#C0C0C0")
        bf.grid(row=5, column=0, columnspan=2, pady=10)
        Button(bf, text="Speichern", command=_save, **btn_cfg).pack(side="left", padx=5)
        Button(bf, text="Abbrechen", command=win.destroy, **btn_cfg).pack(side="left", padx=5)
        win.bind("<Escape>", lambda _e: win.destroy())
        win.bind("<Return>", lambda e: self._on_dialog_return(e, _save))
        win.grid_columnconfigure(1, weight=1)
        self._fit_and_center(win, min_w=400)
        start_entry.focus_set()
        start_entry.select_range(0, END)

    def _check_suspend_gap(self) -> None:
        """Erkennt Suspend/Hibernate zwischen zwei Timer-Ticks und stoppt rückdatiert.

        Prinzip: ``time.monotonic()`` steht während Suspend still (Linux,
        CLOCK_MONOTONIC), ``time.time()`` läuft weiter. Die Differenz der
        beiden Deltas zwischen zwei Ticks ist daher ≈ die Suspend-Dauer;
        ein reiner UI-Freeze bewegt beide Uhren gleich (gap ≈ 0). Bei
        gap ≥ ``SUSPEND_GAP_SECONDS`` werden alle aktiven Sessions auf den
        letzten Tick VOR dem Suspend rückdatiert gestoppt (Wochenende im
        Standby zählt nicht als Arbeitszeit) und eine offene Pause ebenso
        rückdatiert geschlossen.

        Muss als ERSTE Anweisung des Timer-Ticks laufen — sonst würde nach dem
        Aufwachen zuerst der abgelaufene Pausen-Countdown ``_finish_break``
        mit Auto-Resume auslösen und die Session auf „jetzt" weiterbuchen.

        Unter Windows zählt ``time.monotonic()`` (GetTickCount64) Sleep und
        Hibernate MIT — der Detektor hätte dort nie gefeuert. Daher liefert
        ``_suspend_excluding_monotonic`` unter Windows
        QueryUnbiasedInterruptTime (ohne Schlafzeit).

        Dokumentierte Grenzen: Suspend < 180 s zählt als Arbeit (gewollt,
        Kurzpausen-Regel); manuelle Uhr-/NTP-Vorwärtssprünge > 3 min wirken
        wie Suspend (selten, akzeptiert). Ob QueryUnbiasedInterruptTime auch
        im Modern Standby (S0ix) pausiert, ist nicht verifiziert — dort
        greift notfalls weiter der Idle-Auto-Stop nach dem Aufwachen.
        """
        now_wall, now_mono = time.time(), _suspend_excluding_monotonic()
        prev_wall = self._last_tick_wall
        gap = (now_wall - prev_wall) - (now_mono - self._last_tick_monotonic)
        self._last_tick_wall, self._last_tick_monotonic = now_wall, now_mono
        if gap < SUSPEND_GAP_SECONDS:
            return
        active = [key for key, running in self.session_active.items() if running]
        if not active and not self._break_active:
            return

        stop_dt = datetime.fromtimestamp(prev_wall)  # letzter Tick vor dem Suspend
        if self._session_started_ts > 0:
            stop_dt = max(stop_dt, datetime.fromtimestamp(self._session_started_ts))

        if self._break_active:
            # Offene Pause rückdatiert schließen. Bewusst NICHT _finish_break:
            # das würde resumen bzw. auf „jetzt" buchen.
            break_project = self._last_break_project or self._get_project_silent()
            break_user = self._last_break_user or self._get_name_silent()
            if break_project and break_user and self.db_conn:
                log_break_stop(project=break_project, name=break_user, ended_at=stop_dt, conn=self.db_conn)
            self._break_active = False
            self._break_end_ts = 0.0
            self._break_started_ts = 0.0
            self._current_break_source = ""
            self.break_time_label.config(text="")
            if self._mini_toplevel:
                self._mini_break_label.config(text="")

        # Alle aktiven Sessions schließen (Muster aus _on_closing: über
        # session_active iterieren, nicht über die Combobox-Auswahl).
        if self.db_conn:
            for session_name, session_project in active:
                log_stop(project=session_project, name=session_name, timestamp=stop_dt, conn=self.db_conn)
                self.session_active[(session_name, session_project)] = False

        self.timer_running = False
        self.timer_start_time = None
        self._session_started_ts = 0.0
        self._idle_check_counter = 0
        self._pomodoro_work_deadline_ts = 0.0
        self._paused_pomodoro_remaining_seconds = 0
        self._pomodoro_cycles = 0

        # Getippte Notiz sichern, bevor der Refresh das Notizfeld neu lädt
        # (gleiches Muster wie stop_session/_start_break/_finish_break).
        self._flush_pending_note()
        self._mark_dirty()
        self._force_date_refresh()
        self._set_button_state_idle()

        gap_minutes = int(gap // 60)
        logger.info("Standby erkannt (~%s min) — Session(s) rückdatiert gestoppt (Stop: %s).", gap_minutes, stop_dt)
        self.write(
            f"Standby erkannt (~{gap_minutes} min) — Session automatisch gestoppt (Stop: {stop_dt:%d-%m-%Y %H:%M})."
        )
        self._bring_main_window_to_front()
        self.timer_subtitle_label.config(text=f"Automatisch gestoppt (Standby ~{gap_minutes} min)", fg="#B58900")

    def _check_day_rollover(self) -> None:
        """Erkennt den Tageswechsel zwischen zwei Timer-Ticks.

        Läuft eine Session über Mitternacht und zeigt das Datumsfeld noch den
        alten „heute"-Tag, rollt es auf den neuen Tag — sonst friert die
        Anzeige um 00:00 ein (``_is_viewing_today()`` wird False, die Anzeige
        fällt auf die Vortagssumme zurück und tickt nicht mehr). Ein bewusst
        gewähltes anderes Datum bleibt unangetastet.
        """
        today = datetime.today().date()
        prev = self._timer_last_date
        if today == prev:
            return
        self._timer_last_date = today
        if not any(self.session_active.values()):
            return
        if self._get_selected_date() != prev.strftime(UI_DATE_FORMAT):
            return  # Nutzer betrachtet bewusst einen anderen Tag
        # Wie in _step_date: Notiz des alten Tages sichern, bevor der
        # Notiz-Kontext mit dem Datum wechselt.
        self._flush_pending_note()
        self.date_entry.delete(0, END)
        self.date_entry.insert(0, today.strftime(UI_DATE_FORMAT))
        self._on_date_changed()

    def update_timer_realtime(self):
        """Update the timer label with the elapsed time.

        Der eigentliche Tick läuft in ``_timer_tick``; eine Exception dort
        wird geloggt, der Folgetick aber im ``finally`` trotzdem geplant —
        sonst stürbe die after-Kette (Timer, Pomodoro, Idle-Auto-Stop,
        Standby-Erkennung) dauerhaft."""
        try:
            self._timer_tick()
        except Exception:
            logger.exception("Fehler im Timer-Tick")
        finally:
            # Adaptives Intervall: bei laufender Session/Pause sekundengenau
            # (1 s), im Leerlauf seltener (3 s) — reduziert unnötige
            # Hintergrund-Ticks (Energie-/Standby-Hygiene), ohne die Anzeige
            # spürbar zu verzögern. _check_suspend_gap (Schwelle 180 s) und
            # der Idle-Auto-Stop (nur im Aktiv-Zweig, dort weiterhin 1 s)
            # bleiben davon unberührt.
            active = self.timer_running or self._break_active
            self._reschedule_timer(1000 if active else 3000)

    def _timer_tick(self):
        self._check_suspend_gap()
        self._check_day_rollover()
        self._maybe_remind()
        project = self._get_project_silent()
        name = self._get_name_silent()

        if self._break_active:
            if self._current_break_kind == "manual":
                elapsed = max(0, int(time.time() - self._break_started_ts))
                bmin, bsec = divmod(elapsed, 60)
                break_text = f"{bmin:02}:{bsec:02}"
            else:
                remaining = max(0, int(self._break_end_ts - time.time()))
                bmin, bsec = divmod(remaining, 60)
                break_text = f"{bmin:02}:{bsec:02}"
                if remaining == 0:
                    self._finish_break(play_sound=True, bring_to_front=True)
            self.break_time_label.config(text=break_text)
            if self._mini_toplevel:
                self._mini_break_label.config(text=break_text)
        else:
            self.break_time_label.config(text="")
            if self._mini_toplevel:
                self._mini_break_label.config(text="")

        if project is not None and name and self.session_active.get((name, project)):
            view_date = self._get_selected_date()
            # Gecachte Tagesdauer statt DB-Scan pro Sekunde (siehe _get_cached_daily_duration).
            daily_dur = self._get_cached_daily_duration(project, name, view_date)
            # Auch während einer Pomodoro-Pause weiterzählen: die Session bleibt
            # dort in der DB offen (Pause = Arbeitszeit by design), daher muss
            # die Anzeige der späteren Buchung entsprechen — sonst fällt sie
            # während der Pause auf die gespeicherte Dauer zurück und zählt
            # nach dem Resume ab null. (Bei manueller Pause ist die Session in
            # der DB gestoppt und session_active False → dieser Zweig läuft
            # dann gar nicht.)
            if (self.timer_running or self._break_active) and self._is_viewing_today():
                start_ts = self._live_segment_start_today()
                elapsed_time = time.time() - start_ts + daily_dur
            else:
                elapsed_time = daily_dur
            minutes, seconds = divmod(elapsed_time, 60)
            hours, minutes = divmod(minutes, 60)
            time_text = f"{int(hours):02}:{int(minutes):02}:{int(seconds):02}"
            self.timer_time_label.config(text=time_text)
            self.timer_subtitle_label.config(text=self._timer_subtitle_text(project))
            if self._mini_toplevel:
                self._mini_timer_label.config(text=time_text)

            # Update total time label less frequently (every 30s)
            self._total_update_counter += 1
            if self._total_update_counter >= 30:
                self._total_update_counter = 0
                self._refresh_total_label(project, name)
                # Wochen-Kachel periodisch mitziehen — aber nur die aktuelle
                # Woche (vergangene Wochen ändern sich nicht von selbst) und
                # ohne Cache-Invalidierung: die Caches spiegeln gespeicherte
                # DB-Zustände, die dieser Tick nicht ändert; der Live-Anteil
                # der laufenden Session wird separat addiert.
                if self._week_view_active and self.week_view.shows_current():
                    self._refresh_week_view()

            if self.pomodoro_enabled and not self._break_active and self.timer_running:
                if self._pomodoro_work_deadline_ts <= 0:
                    self._pomodoro_work_deadline_ts = time.time() + (self.pomodoro_work_minutes * 60)
                if time.time() >= self._pomodoro_work_deadline_ts:
                    self._pomodoro_cycles += 1
                    long_break_due = (self._pomodoro_cycles % max(1, self.pomodoro_long_break_every)) == 0
                    break_minutes = self.pomodoro_long_break_minutes if long_break_due else self.pomodoro_break_minutes
                    break_kind = "long" if long_break_due else "short"
                    self._pomodoro_work_deadline_ts = 0.0
                    self._start_break(
                        break_kind=break_kind,
                        break_minutes=break_minutes,
                        is_auto=True,
                        source_label="pomodoro_break",
                        timed_break=True,
                    )
                    if long_break_due:
                        # POM-02: Kadenz nach jeder langen Pause auf 0 zurücksetzen,
                        # damit "Lange Pause alle N" Intervalle SEIT der letzten
                        # langen Pause zählt — robust gegen eine mid-session
                        # geänderte pomodoro_long_break_every. Reset erst NACH
                        # _start_break, damit der geloggte pomodoro_cycle stimmt.
                        self._pomodoro_cycles = 0

            # Auto-Stop bei langer systemweiter Inaktivität (~alle 30 s geprüft).
            self._maybe_auto_stop_idle()

        # Heartbeat: bei offener Session/Pause ca. minütlich last_seen
        # persistieren — nach Absturz/SIGKILL schließt close_stale_sessions
        # den verwaisten Start auf diesen Zeitpunkt statt mit Null-Dauer.
        # Im Leerlauf bewusst keine Schreibzugriffe (Standby-Hygiene).
        if (any(self.session_active.values()) or self._break_active) and (
            time.time() - self._last_heartbeat_ts >= HEARTBEAT_INTERVAL_SECONDS
        ):
            self._last_heartbeat_ts = time.time()
            write_heartbeat(self.db_conn)

        if self._db_dirty and (time.time() - self._db_dirty_since) >= 2:
            self._force_date_refresh()

    def _reschedule_timer(self, delay_ms: int) -> None:
        """Plant den nächsten ``update_timer_realtime``-Tick, storniert einen
        bereits anstehenden. ``delay_ms=0`` erzwingt ein sofortiges Neu-Ticken
        (z. B. beim Start einer Session aus dem Leerlauf, damit die Anzeige nicht
        bis zum nächsten langsamen Leerlauf-Tick wartet)."""
        if self._timer_after_id is not None:
            with contextlib.suppress(Exception):
                self.master.after_cancel(self._timer_after_id)
            self._timer_after_id = None
        if not self._closing:
            self._timer_after_id = self.master.after(delay_ms, self.update_timer_realtime)

    def _maybe_auto_stop_idle(self):
        """Stoppt eine laufende Session nach ``idle_timeout_minutes`` Minuten
        systemweiter Inaktivität. Wird nur ~alle 30 Sekunden tatsächlich geprüft,
        da die OS-Idle-Abfrage nicht jede Sekunde nötig ist. Ist keine
        Idle-Erkennung verfügbar (``get_idle_seconds`` → ``None``), passiert nichts.

        Der Stop wird um die Idle-Dauer **rückdatiert** — die Inaktivität selbst
        zählt nicht als Arbeitszeit. Kurze Abwesenheiten (z. B. eine 5-min-
        Pomodoro-Pause) bleiben Arbeitszeit: die Schwelle ist
        ``idle_timeout_minutes`` (Default 60, 0 = deaktiviert) und während
        einer aktiven Pause (``_break_active``) wird gar nicht geprüft."""
        if self.idle_timeout_minutes <= 0 or not self.timer_running or self._break_active:
            return
        self._idle_check_counter += 1
        if self._idle_check_counter < 30:
            return
        self._idle_check_counter = 0
        idle = get_idle_seconds()
        if idle is None:
            return
        if idle >= self.idle_timeout_minutes * 60:
            mins = int(idle // 60)
            stop_ts = self._idle_backdated_stop(idle)
            logger.info(
                "Auto-Stop: System seit ~%s min inaktiv — Session wird gestoppt (Stop rückdatiert auf %s).",
                mins,
                stop_ts.strftime("%H:%M"),
            )
            self.write(
                f"Session wegen Inaktivität (~{mins} min) automatisch gestoppt (Stop rückdatiert auf {stop_ts:%H:%M})."
            )
            self.stop_session(stop_timestamp=stop_ts)
            # Sichtbar machen: Fenster nach vorn + bleibender Hinweis im Untertitel
            # (wird erst beim nächsten Start/Statuswechsel überschrieben).
            self._bring_main_window_to_front()
            self.timer_subtitle_label.config(
                text=f"Automatisch gestoppt (Inaktivität ~{mins} min, Stop {stop_ts:%H:%M})", fg="#B58900"
            )

    def _idle_backdated_stop(self, idle: float) -> datetime:
        """Stop-Zeitpunkt, rückdatiert auf den Beginn von ``idle`` Sekunden Inaktivität.

        Über Epoch-Sekunden statt ``datetime.now() - timedelta``: naiv
        gerechnet läge der Stop nach einer Zeitumstellung während der
        Inaktivität eine Stunde daneben. Nie vor den Session-Start (Clamp
        gegen Idle-Zähler-Artefakte nach Resume).
        """
        stop_ts = datetime.fromtimestamp(time.time() - idle)
        if self._session_started_ts > 0:
            stop_ts = max(stop_ts, datetime.fromtimestamp(self._session_started_ts))
        return stop_ts

    def update_timer(self, duration):
        """Update the timer label with the daily elapsed time."""
        project = self._get_project_silent()
        name = self._get_name_silent()

        if project is not None and name:
            # Wie in update_timer_realtime: Pomodoro-Pause (Session in DB offen,
            # session_active True) zählt in der Anzeige weiter.
            live = self.timer_running or (self._break_active and self.session_active.get((name, project), False))
            if live and self._is_viewing_today():
                start_ts = self._live_segment_start_today()
                elapsed_time = time.time() - start_ts + duration
            else:
                elapsed_time = duration
            minutes, seconds = divmod(elapsed_time, 60)
            hours, minutes = divmod(minutes, 60)
            time_text = f"{int(hours):02}:{int(minutes):02}:{int(seconds):02}"
            self.timer_time_label.config(text=time_text)
            self.timer_subtitle_label.config(text=self._timer_subtitle_text(project))
            if self._mini_toplevel:
                self._mini_timer_label.config(text=time_text)
        else:
            self.write("Ungültiges Projekt oder Name.", error=True)

    def _get_project_silent(self):
        """Get project without validation errors (for timer updates)."""
        val = self._active_project_combo().get().strip()
        return val if val else None

    def _get_name_silent(self):
        """Get name without validation errors (for timer updates)."""
        val = self.name_entry.get().strip()
        return val if val else None

    def _selected_date_iso(self) -> str | None:
        """Aktuell gewähltes Datum (DD-MM-YYYY) als ISO (YYYY-MM-DD) oder None."""
        try:
            return datetime.strptime(self._get_selected_date(), UI_DATE_FORMAT).strftime(DATE_FORMAT)
        except ValueError:
            return None

    def _load_note(self) -> None:
        """Lädt Notiz + Übertragungs-Status für aktuellen Benutzer + Datum + Projekt."""
        if not getattr(self, "note_entry", None) or not self.db_conn:
            return
        name = self._get_name_silent()
        project = self._get_project_silent()
        date_iso = self._selected_date_iso()
        if not name or not project or not date_iso:
            self.note_entry.delete("1.0", END)
            self._transferred_var.set(False)
            self.transferred_check.configure(state="disabled")
            self._note_loaded_key = None
            self._on_note_typing()
            return
        meta = get_daily_meta(self.db_conn, name, project, date_iso)
        self.note_entry.delete("1.0", END)
        self.note_entry.insert("1.0", meta["note"])
        self._transferred_var.set(meta["transferred"])
        self.transferred_check.configure(state="normal")
        self._note_loaded_key = (name, project, date_iso)
        self._note_loaded_text = meta["note"]
        self.note_entry.edit_reset()  # Strg+Z im Feld nicht über den Ladevorgang hinaus
        self._on_note_typing()

    def _flush_pending_note(self) -> bool:
        """Persistiert eine noch nicht gespeicherte Notiz aus dem Eingabefeld.

        Wird vor Aktionen (Session-Start/Stop/Pause, Datums-/Projekt-/
        Benutzerwechsel, Pausen-Übergänge, Fenster-Schließen) aufgerufen, damit
        eine getippte Notiz nicht durch einen folgenden ``_load_note``-Reload
        verloren geht (FocusOut feuert nicht zuverlässig vor Button-Kommandos).

        Gespeichert wird unter dem Schlüssel, unter dem die Notiz **geladen**
        wurde (``_note_loaded_key`` = (Benutzer, Projekt, ISO-Datum)) — nicht
        unter der aktuellen Combobox-Auswahl. So landet der Text auch dann beim
        richtigen Eintrag, wenn der Flush erst NACH einem Wechsel feuert.
        Speichert nur bei Abweichung vom geladenen Stand; True = gespeichert.
        """
        if not getattr(self, "note_entry", None) or not self.db_conn:
            return False
        if self._note_loaded_key is None:
            return False
        name, project, date_iso = self._note_loaded_key
        raw = self.note_entry.get("1.0", "end-1c")
        if raw == self._note_loaded_text:
            # Unberührt — nie zurückschreiben (eine überlange, z. B. durch
            # Zusammenführen entstandene Notiz würde sonst still gekürzt).
            return False
        cleaned = clamp_note(raw)
        if cleaned == self._note_loaded_text:
            return False
        # Feld auf die normalisierte Form bringen (Kürzung sichtbar machen).
        if cleaned != raw:
            self.note_entry.delete("1.0", END)
            self.note_entry.insert("1.0", cleaned)
        truncated = note_word_count(raw) > NOTE_MAX_WORDS or len(raw.strip().splitlines()) > 6
        self._on_note_typing()
        set_daily_note(self.db_conn, name, project, date_iso, cleaned)
        self._note_loaded_text = cleaned
        if truncated:
            # Nie still kürzen: sichtbar machen, was passiert ist.
            self._flash_status(f"Notiz auf {NOTE_MAX_WORDS} Wörter / 6 Zeilen gekürzt gespeichert.")
        return True

    def _on_transferred_toggled(self) -> None:
        """Speichert den »übertragen«-Status (mit heutigem Datum) für Projekt + Tag."""
        if not getattr(self, "transferred_check", None) or not self.db_conn:
            return
        # Unter dem Schlüssel schreiben, dessen Notiz/✓ gerade ANGEZEIGT wird
        # (wie _flush_pending_note) — Häkchen und Notizfeld gehören zusammen.
        if self._note_loaded_key is None:
            return
        name, project, date_iso = self._note_loaded_key
        transferred = bool(self._transferred_var.get())
        today_iso = datetime.now().date().strftime(DATE_FORMAT)
        set_daily_transferred(self.db_conn, name, project, date_iso, transferred, today_iso)
        # Start/Stop-Liste neu zeichnen, damit der ✓-Status dort sofort erscheint.
        self.update_db_content()
        # Wochenansicht ggf. aktualisieren (Schraffur + ✓-Badge).
        if self._week_view_active:
            self._refresh_week_view()

    def _on_note_return(self, _event=None) -> str:
        """Enter im Notizfeld: speichern, aber KEINEN Zeilenumbruch einfügen.

        Umbrüche fügt Shift+Enter ein (``_on_note_shift_return``); ``"break"``
        unterdrückt den Standard-Umbruch des Text-Widgets.
        """
        self._on_note_changed()
        return "break"

    def _on_note_shift_return(self, _event=None) -> str:
        """Shift+Enter im Notizfeld: Zeilenumbruch einfügen (Enter speichert)."""
        w = self.note_entry
        # Wie das native tk::TextInsert: eine aktive Selektion wird durch die
        # Eingabe ersetzt — sonst bliebe die Markierung neben dem Umbruch stehen.
        if w.tag_ranges("sel"):
            w.delete("sel.first", "sel.last")
        w.insert("insert", "\n")
        return "break"

    def _on_note_typing(self) -> None:
        """Nach jeder Änderung im Notizfeld: Platzhalter, Höhe, Wortzähler."""
        self._update_note_placeholder()
        self._autosize_note_entry()
        self._update_note_counter()

    def _autosize_note_entry(self) -> None:
        """Notizfeld wächst mit dem Inhalt: 1 Zeile bis ``note_field_max_lines``.

        Gezählt werden *Anzeige*-Zeilen (inkl. Wortumbruch), nicht nur
        harte Umbrüche. Vor dem ersten Layout liefert Tk 0 — dann bleibt die
        Höhe unverändert und der <Configure>-Handler misst nach.
        """
        w = getattr(self, "note_entry", None)
        if w is None:
            return
        max_lines = int(self.config.get("note_field_max_lines", 4))
        try:
            res = w.count("1.0", "end-1c", "displaylines")
            lines = (res[0] if isinstance(res, tuple) else res) or 0
            lines += 1  # count() liefert Zeilen-*Übergänge*
        except Exception:  # noqa: BLE001 — Messung ist Best-Effort
            return
        if not w.get("1.0", "end-1c"):
            lines = 1
        target = max(1, min(max_lines, lines))
        if int(w.cget("height")) != target:
            w.configure(height=target)

    def _update_note_counter(self) -> None:
        """Wortzähler erst kurz vor dem Limit (weiches Limit, GOV.UK-Muster)."""
        lbl = getattr(self, "_note_counter_label", None)
        if lbl is None:
            return
        n = note_word_count(self.note_entry.get("1.0", "end-1c"))
        if n > NOTE_MAX_WORDS:
            lbl.config(text=f"{n}/{NOTE_MAX_WORDS} Wörter - zu lang", fg="#B00020")
        elif n >= NOTE_MAX_WORDS - 9:
            lbl.config(text=f"{n}/{NOTE_MAX_WORDS} Wörter", fg="#404040")
        else:
            lbl.config(text="")

    def _on_note_escape(self, _event=None) -> str:
        """Esc im Notizfeld: ungespeicherte Änderung verwerfen, Fokus abgeben."""
        current = self.note_entry.get("1.0", "end-1c")
        if self._note_loaded_key is not None and current != self._note_loaded_text:
            self.note_entry.delete("1.0", END)
            self.note_entry.insert("1.0", self._note_loaded_text)
            self._on_note_typing()
            self._flash_status("Notiz-Änderung verworfen.", ms=4000)
        self.master.focus_set()
        return "break"

    def _show_note_menu(self, event) -> str:
        """Rechtsklick im Notizfeld: Bearbeiten + frühere Notizen des Projekts.

        Tk-Textfelder haben unter Windows kein eigenes Kontextmenü — ohne
        dieses Menü gäbe es dort kein Kopieren/Einfügen per Maus.
        """
        w = self.note_entry
        menu = Menu(w, tearoff=0)
        # Tk räumt Menüs (samt Kaskade) nicht selbst ab — sonst wächst mit
        # jedem Rechtsklick ein Widget über die App-Laufzeit.
        menu.bind("<Unmap>", lambda _e: menu.after_idle(menu.destroy))
        has_sel = bool(w.tag_ranges("sel"))
        menu.add_command(
            label="Ausschneiden", state="normal" if has_sel else "disabled", command=lambda: w.event_generate("<<Cut>>")
        )
        menu.add_command(
            label="Kopieren", state="normal" if has_sel else "disabled", command=lambda: w.event_generate("<<Copy>>")
        )
        menu.add_command(
            label="Einfügen", command=lambda: (w.event_generate("<<Paste>>"), w.after_idle(self._on_note_typing))
        )
        menu.add_separator()
        recent_menu = Menu(menu, tearoff=0)
        name, project = self._get_name_silent(), self._get_project_silent()
        recent = (
            get_recent_notes(self.db_conn, name, project, exclude_date=self._selected_date_iso())
            if name and project
            else []
        )
        for note in recent:
            label = " ".join(note.split())
            if len(label) > 60:
                label = label[:57] + "..."
            recent_menu.add_command(label=label, command=lambda n=note: self._insert_recent_note(n))
        if recent:
            menu.add_cascade(label="Frühere Notizen", menu=recent_menu)
        else:
            menu.add_command(label="Frühere Notizen (keine)", state="disabled")
        menu.add_separator()
        changed = self._note_loaded_key is not None and w.get("1.0", "end-1c") != self._note_loaded_text
        menu.add_command(
            label="Änderung verwerfen",
            accelerator="Esc",
            state="normal" if changed else "disabled",
            command=self._on_note_escape,
        )
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def _insert_recent_note(self, note: str) -> None:
        """Frühere Notiz übernehmen: leeres Feld → einsetzen, sonst anhängen."""
        w = self.note_entry
        current = w.get("1.0", "end-1c").strip()
        if not current:
            w.delete("1.0", END)
            w.insert("1.0", note)
        else:
            w.insert("end-1c", ("\n" if "\n" in note else " ") + note)
        w.focus_set()
        w.mark_set("insert", "end-1c")
        self._on_note_typing()
        # Sofort speichern — wie Enter; sonst ginge die Übernahme bei einem
        # Datumswechsel ohne Fokus-Verlust verloren (Flush fängt das zwar ab,
        # aber Liste/Woche sollen die Notiz direkt zeigen).
        self._on_note_changed()

    def _update_note_placeholder(self) -> None:
        """Blendet das „Notiz…"-Overlay ein, solange das Feld leer ist."""
        ph = getattr(self, "_note_placeholder", None)
        if ph is None:
            return
        if self.note_entry.get("1.0", "end-1c"):
            ph.place_forget()
        else:
            ph.place(in_=self.note_entry, x=4, y=2)

    def _on_note_changed(self, _event=None) -> None:
        """FocusOut/Return des Notizfeldes: speichern und Ansichten aktualisieren."""
        if not self._flush_pending_note():
            return
        # Start/Stop-Liste neu zeichnen, damit die Notiz dort sofort erscheint.
        self.update_db_content()
        # Wochenansicht ggf. aktualisieren, damit Tooltips die Notiz zeigen.
        if self._week_view_active:
            self._refresh_week_view()

    def _refresh_total_label(self, project: str | None = None, name: str | None = None):
        """Zweite Zeile der Timer-Kachel (Tag/KW aller Projekte) + Pausensumme.

        »Tag 3:20 h · KW 22:46 h« = alle Projekte des angezeigten Tages bzw.
        seiner ISO-Woche (gespeicherte Sessions + Live-Anteil, wenn heute) —
        dieselben Zahlen wie in der Wochenansicht. Die Gesamtzeit des gewählten
        Projekts über alle Tage steht im Tooltip.
        """
        if not self.db_conn:
            return
        if project is None:
            project = self._get_project_silent()
        if name is None:
            name = self._get_name_silent()
        if not name:
            self.timer_total_label.config(text="")
            self._timer_total_tip.set_text("")
            self.break_total_label.config(text="")
            self._break_total_tip.set_text("")
            return

        view_day = datetime.strptime(self._get_selected_date(), UI_DATE_FORMAT).date()
        day_h, week_h = self._tile_day_week_hours(name, view_day)
        kw = view_day.isocalendar()[1]
        self.timer_total_label.config(text=f"Tag {fmt_hours_hm(day_h)} \u00b7 KW {fmt_hours_hm(week_h)}")
        tip = f"Tag = alle Projekte am {view_day:%d.%m.%Y}, KW = alle Projekte der KW {kw}"
        if project:
            total_key = (name, project)
            if total_key != self._total_cache_key:
                self._total_cache_val = calculate_duration(project=project, name=name, conn=self.db_conn)
                self._total_cache_key = total_key
            tip = f"Projekt »{project}« gesamt (alle Tage): {fmt_hours_hm(self._total_cache_val / 3600)}\n" + tip
        self._timer_total_tip.set_text(tip)

        view_date = self._get_selected_date()
        break_key = (name, view_date)
        if break_key != self._break_cache_key:
            self._break_cache_val = calculate_daily_break_duration(name=name, date=view_date, conn=self.db_conn)
            self._break_cache_key = break_key
        brk = self._break_cache_val
        b_min, b_sec = divmod(int(brk), 60)
        b_hr, b_min = divmod(b_min, 60)
        if brk > 0:
            self.break_total_label.config(text=f"Pause: {b_hr:02}:{b_min:02}:{b_sec:02}")
            when = "heute" if self._is_viewing_today() else f"am {view_day:%d.%m.%Y}"
            self._break_total_tip.set_text(f"Pausenzeit {when}")
        else:
            self.break_total_label.config(text="")
            self._break_total_tip.set_text("")

    def _tile_day_week_hours(self, name: str, view_day) -> tuple[float, float]:
        """(Tag, KW) in Stunden für die Timer-Kachel — alle Projekte.

        Gespeicherte Sessions der ISO-Woche kommen aus EINEM gecachten Scan
        (Invalidierung mit den übrigen Dauer-Caches); der Live-Anteil der
        laufenden Sitzung wird bei jedem Aufruf frisch addiert. Jeder
        (Projekt, Tag)-Wert wird wie in der Wochenansicht minutengerundet,
        damit beide Anzeigen dieselben Summen zeigen.
        """
        monday = view_day - timedelta(days=view_day.weekday())
        key = (name, monday)
        if key != self._tile_week_cache_key:
            rows = compute_last_n_days_hours_by_project(self.db_conn, name, n=7, end_date=monday + timedelta(days=6))
            self._tile_week_cache_val = {iso: by for iso, by in rows}
            self._tile_week_cache_key = key
        week = {iso: dict(by) for iso, by in self._tile_week_cache_val.items()}
        live_project = self._running_project()
        today_iso = datetime.now().date().strftime(DATE_FORMAT)
        if live_project and today_iso in week:
            live_h = max(0.0, time.time() - self._live_segment_start_today()) / 3600
            week[today_iso][live_project] = week[today_iso].get(live_project, 0.0) + live_h
        per_day = {iso: sum(round_hours_to_minutes(h) for h in by.values()) for iso, by in week.items()}
        return per_day.get(view_day.strftime(DATE_FORMAT), 0.0), sum(per_day.values())

    def open_stats_dashboard(self):
        """Öffnet das Dashboard; startet den Server lazy beim ersten Klick.

        Der Dash-Stack wird erst hier hochgefahren (nicht beim App-Start) —
        Sessions ohne Statistik-Nutzung zahlen so weder Importzeit noch den
        dauerhaften Speicher des Webprozesses.
        """
        if not self._stats_port:
            self.write("Dashboard-Port nicht verfügbar.", error=True)
            return
        if self._is_dashboard_running():
            self._open_dashboard_in_browser()
            return
        if self._start_stats_dashboard is None:
            self.write("Dashboard läuft noch nicht.", error=True)
            return
        if self._stats_dashboard_pending:
            return  # Start läuft bereits; Browser öffnet, sobald der Port antwortet.
        self._stats_dashboard_pending = True
        self._set_stats_menu_state("disabled")
        self.write("Dashboard wird gestartet ...")
        self._start_stats_dashboard()
        self._poll_stats_dashboard_ready(time.time() + 30.0)

    def _poll_stats_dashboard_ready(self, deadline: float) -> None:
        """Wartet per after()-Poll auf den Dashboard-Port und öffnet den Browser."""
        if self._closing:
            return
        if self._is_dashboard_running():
            self._stats_dashboard_pending = False
            self._set_stats_menu_state("normal")
            self._open_dashboard_in_browser()
            return
        if time.time() >= deadline:
            self._stats_dashboard_pending = False
            self._set_stats_menu_state("normal")
            self.write("Dashboard-Start fehlgeschlagen (Timeout) — siehe Log.", error=True)
            return
        self.master.after(250, lambda: self._poll_stats_dashboard_ready(deadline))

    def _open_dashboard_in_browser(self) -> None:
        try:
            url = f"http://127.0.0.1:{self._stats_port}/"
            logger.info("Dashboard geöffnet: %s", url)
            webbrowser.open(url)
        except Exception as e:
            self.write(f"Dashboard konnte nicht geöffnet werden: {e}", error=True)

    def _is_dashboard_running(self):
        if not self._stats_port:
            return False
        return _dashboard_http_ok(self._stats_port)
