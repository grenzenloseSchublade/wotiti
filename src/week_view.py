"""Wochen-Kachel („Zeitmaschine"): Kalenderwoche mit projektweise gefärbten Balken.

Aus ``app.py`` extrahiert; hält eine Back-Referenz auf die App für DB-Verbindung,
Config, Formatierung und Refresh-Hooks. Die Kachel überlagert per ``place()``
die Tagesliste und wird über den „Woche ›"/„‹ Tag"-Link umgeschaltet. Ein
Umschalter „Woche | Monat" zeigt statt der Woche die Monatsübersicht
(``month_view.MonthView``) im selben Bereich.
"""

import logging
from datetime import date, datetime, timedelta
from tkinter import Button, Frame, Label, messagebox
from tkinter import font as tkfont

from absence_dialog import show_absence_menu
from db_helper import get_absences_for_range, get_daily_meta_for_range, set_daily_transferred_bulk
from month_view import (
    ABSENCE_FG,
    GREEN,
    MONTHS_DE,
    RED,
    MonthView,
    attach_tip,
    effective_target,
    fit_count,
    fmt_signed_hm,
    load_rounded_hours,
    safe_winfo_containing,
    text_width,
)
from ui_widgets import WEEK_PROJECT_COLORS, _ToolTip, resolve_project_color
from utils import absence_label, fmt_hours_hm, is_holiday, parse_ui_date, save_config

logger = logging.getLogger(__name__)

_WDAY_DE = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
_BG = "#C0C0C0"


class _CellTip(_ToolTip):
    """Tages-Tooltip, der schweigt, solange der Zeiger über einem Kind-Widget
    mit eigenem Tooltip (Balken-Segment) steht — sonst öffneten sich beim
    direkten Hineinfahren auf ein Segment zwei Tooltips gleichzeitig (die
    Zelle erhält dabei ebenfalls ein <Enter>)."""

    def __init__(self, widget):
        super().__init__(widget, "")
        self.blockers: set[str] = set()

    def _show(self, _event=None):
        under = safe_winfo_containing(self._widget)
        if under is not None and str(under) in self.blockers:
            self._after_id = None
            return
        super()._show(_event)


class WeekView:
    """Baut und rendert die Wochen-Kachel (Modus Woche/Monat); initial verborgen."""

    def __init__(self, app, parent: Frame):
        self.app = app
        self.active = False
        self.mode = "week"  # "week" | "month"
        self.offset = 0  # Tages-Offset in 7er-Schritten, 0 = aktuelle Woche
        self.month_offset = 0  # Monate zurück, 0 = aktueller Monat
        # Legenden-Filter: None = alle Projekte, sonst nur dieses Projekt.
        self.filter_project: str | None = None

        self.frame = Frame(parent, bg=_BG, border=2, relief="sunken", padx=5, pady=5)
        # Per place() über die Listbox gelegt: nimmt exakt 100% des
        # db_content_frame ein, ohne die Grid-Größe zu beeinflussen.
        # place()-Widgets liegen immer über grid()-Widgets (plattformsicher).
        self.frame.place(x=0, y=0, relwidth=1.0, relheight=1.0)
        self.frame.place_forget()  # initial verborgen
        self.frame.grid_columnconfigure(0, weight=1)
        self.frame.grid_rowconfigure(1, weight=1)

        # Navigationszeile: ‹ Titel › (zentriert), rechts „✓ Woche" + Woche|Monat.
        nav_frame = Frame(self.frame, bg=_BG)
        nav_frame.grid(row=0, column=0, sticky="ew", padx=4, pady=(0, 2))

        nav_inner = Frame(nav_frame, bg=_BG)
        nav_inner.pack(side="left", expand=True)

        nav_btn = {
            "bg": _BG,
            "fg": "#000080",
            "font": ("MS Sans Serif", 10, "bold"),
            "relief": "flat",
            "borderwidth": 0,
            "cursor": "hand2",
            "width": 4,
        }
        self._btn_back = Button(nav_inner, text="‹", command=self.scroll_back, **nav_btn)
        self._btn_back.pack(side="left")
        self._back_tip = _ToolTip(self._btn_back, "Eine Woche zurück")

        self._title_label = Label(
            nav_inner, text="Zeitmaschine", bg=_BG, fg="#000080", font=("MS Sans Serif", 10, "bold"), cursor="hand2"
        )
        self._title_label.pack(side="left", padx=4)
        # Klick auf den Titel springt zur aktuellen Woche bzw. zum aktuellen Monat.
        self._title_label.bind("<Button-1>", lambda _e: self.jump_to_current())
        self._title_tip = _ToolTip(self._title_label, "Klick: zurück zur aktuellen Woche")

        self._btn_forward = Button(nav_inner, text="›", command=self.scroll_forward, **nav_btn)
        self._btn_forward.pack(side="left")
        self._btn_forward.configure(state="disabled")
        self._forward_tip = _ToolTip(self._btn_forward, "Eine Woche vor (bis zur aktuellen)")

        # Umschalter „Woche | Monat" (rechts in der Navizeile).
        link = {"bg": _BG, "relief": "flat", "borderwidth": 0, "cursor": "hand2", "padx": 0, "pady": 0}
        mode_frame = Frame(nav_frame, bg=_BG)
        mode_frame.pack(side="right")
        self._btn_week_mode = Button(mode_frame, text="Woche", command=lambda: self.set_mode("week"), **link)
        self._btn_week_mode.pack(side="left")
        Label(mode_frame, text="|", bg=_BG, fg="#888888", font=("MS Sans Serif", 8)).pack(side="left", padx=2)
        self._btn_month_mode = Button(mode_frame, text="Monat", command=lambda: self.set_mode("month"), **link)
        self._btn_month_mode.pack(side="left")
        _ToolTip(self._btn_week_mode, "Kalenderwoche: Balken je Projekt und Tag")
        _ToolTip(self._btn_month_mode, "Monatsübersicht: Soll/Saldo, Gleitzeit, fehlende Tage")

        # „✓ Woche": markiert alle sichtbaren (Projekt, Tag)-Einträge der Woche
        # als übertragen; wenn schon alles übertragen ist, wird zu „↺ Woche"
        # (zurücknehmen). Setzen bleibt dialogfrei (der Toggle selbst ist das
        # Undo); nur das Wochen-Zurücksetzen fragt nach, weil es auch einzeln
        # gesetzte Marker samt ursprünglichem Übertragungsdatum löscht.
        self._btn_transfer = Button(
            nav_frame,
            text="✓ Woche",
            command=self._on_week_transfer,
            bg=_BG,
            fg="#666666",
            font=("MS Sans Serif", 8),
            relief="flat",
            borderwidth=0,
            cursor="hand2",
            state="disabled",
        )
        self._btn_transfer.pack(side="right", padx=(0, 10))
        self._transfer_tip = _ToolTip(self._btn_transfer, "")
        # Sichtbare (Projekt, ISO-Tag)-Paare der aktuell gerenderten Woche +
        # deren KW; wird in refresh() gepflegt und vom Wochen-Button genutzt.
        self._week_items: list[tuple[str, str]] = []
        self._week_kw = 0

        # ── Wochen-Körper: 7 Tageszellen, Legende, Summenzeile ──
        # pack-Reihenfolge = Priorität bei wenig Höhe: Summenzeile, dann
        # Legende; die Tageszellen schrumpfen zuerst.
        self._week_body = Frame(self.frame, bg=_BG)
        self._week_body.grid(row=1, column=0, sticky="nsew")
        # Summenzeile Σ · Soll · Saldo (rechtsbündig, eigene Zeile).
        self._summary_frame = Frame(self._week_body, bg=_BG)
        self._summary_frame.pack(side="bottom", fill="x", padx=4)
        # Legende (Projekt-Farben + Wochensummen, klickbar = Filter).
        self._legend_frame = Frame(self._week_body, bg=_BG)
        self._legend_frame.pack(side="bottom", fill="x", padx=4, pady=(2, 0))
        cells_frame = Frame(self._week_body, bg=_BG)
        cells_frame.pack(side="top", fill="both", expand=True)
        cells_frame.grid_rowconfigure(0, weight=1)

        self._day_frames: list[Frame] = []
        for col in range(7):
            cells_frame.grid_columnconfigure(col, weight=1, uniform="weekday")
            cell = Frame(cells_frame, bg=_BG)
            cell.grid(row=0, column=col, sticky="nsew", padx=2)
            # Klick irgendwo in die Zelle → Übertragen-Ansicht dieses Tages.
            # Einmalig gebunden (persistente Zelle); Kinder binden pro Refresh.
            cell.bind("<Button-1>", lambda _e, c=col: self._on_cell_click(c))
            # Rechtsklick → Abwesenheit eintragen/entfernen (auch Zukunft).
            cell.bind("<Button-3>", lambda e, c=col: self._on_cell_menu(c, e))
            self._day_frames.append(cell)
        # Datum je Zelle (None = nicht klickbar, z. B. Zukunft).
        self._cell_dates: list[date | None] = [None] * 7
        # Alle 7 Tage (Kontextmenü) + Abwesenheiten der gezeigten Woche.
        self._cell_days: list[date | None] = [None] * 7
        self._absences: dict[str, tuple] = {}

        # Ein wiederverwendbarer Tooltip je (persistenter) Tageszelle. Bei jedem
        # Refresh nur den Text tauschen — neue _ToolTip-Instanzen würden ihre
        # add="+"-Bindings auf den langlebigen Zellen unbegrenzt akkumulieren.
        self._cell_tips = [_CellTip(cell) for cell in self._day_frames]
        self._seg_tips: list[_ToolTip] = []

        self._legend_font = tkfont.Font(font=("MS Sans Serif", 8, "bold"))

        # ── Monats-Körper ──
        self.month_view = MonthView(self, self.frame)
        self.month_view.frame.grid(row=1, column=0, sticky="nsew")
        self.month_view.frame.grid_remove()

        self._update_mode_buttons()
        # Breitenabhängige Kürzung der Legende: bei Größenänderung neu rendern.
        self._last_width = 0
        self._resize_after: str | None = None
        self.frame.bind("<Configure>", self._on_configure, add="+")

    # ------------------------------------------------------------------
    # Filterzustand
    # ------------------------------------------------------------------
    @property
    def all_projects(self) -> bool:
        return self.filter_project is None

    # ------------------------------------------------------------------
    # Sichtbarkeit + Navigation
    # ------------------------------------------------------------------
    def show(self) -> None:
        self.active = True
        # place() über Listbox — 100% Größe, plattformsicher.
        self.frame.place(x=0, y=0, relwidth=1.0, relheight=1.0)
        # Breite für die Legenden-Kürzung schon beim ersten Render kennen —
        # und den folgenden <Configure> nicht als Größenänderung werten.
        self.frame.update_idletasks()
        self._last_width = self.frame.winfo_width()
        self.refresh()

    def hide(self) -> None:
        self.active = False
        self.frame.place_forget()

    def content_width(self) -> int:
        """Nutzbare Breite für Legende/Fußzeilen (Pixel; <= 1 = noch kein Layout).

        Gemessen am per place() gesetzten Kachel-Frame — die Grid-Kinder können
        breiter gemeldet werden, als sichtbar ist (Inhalt treibt reqwidth).
        """
        width = self.frame.winfo_width()
        return width - 2 * (2 + 5 + 4) if width > 1 else width

    def _on_configure(self, event) -> None:
        if not self.active or abs(event.width - self._last_width) < 8:
            return
        self._last_width = event.width
        if self._resize_after is not None:
            self.frame.after_cancel(self._resize_after)
        self._resize_after = self.frame.after(200, self._refresh_after_resize)

    def _refresh_after_resize(self) -> None:
        self._resize_after = None
        if self.active:
            self.refresh()

    def set_mode(self, mode: str, refresh: bool = True) -> None:
        """Schaltet zwischen Woche und Monat um."""
        if mode not in ("week", "month") or mode == self.mode:
            return
        self.mode = mode
        if mode == "month":
            self._week_body.grid_remove()
            self.month_view.frame.grid()
            self._btn_transfer.pack_forget()
        else:
            self.month_view.frame.grid_remove()
            self._week_body.grid()
            self._btn_transfer.pack(side="right", padx=(0, 10))
        self._update_mode_buttons()
        if refresh and self.active:
            self.refresh()

    def _update_mode_buttons(self) -> None:
        on = {"fg": "#000000", "font": ("MS Sans Serif", 8, "bold")}
        off = {"fg": "#000080", "font": ("MS Sans Serif", 8, "underline")}
        self._btn_week_mode.configure(**(on if self.mode == "week" else off))
        self._btn_month_mode.configure(**(on if self.mode == "month" else off))
        if self.mode == "month":
            self._back_tip.set_text("Einen Monat zurück")
            self._forward_tip.set_text("Einen Monat vor (bis zum aktuellen)")
            self._title_tip.set_text("Klick: zurück zum aktuellen Monat")
        else:
            self._back_tip.set_text("Eine Woche zurück (Datum wandert mit)")
            self._forward_tip.set_text("Eine Woche vor (bis zur aktuellen; Datum wandert mit)")
            self._title_tip.set_text("Klick: zurück zur aktuellen Woche")

    def scroll_back(self) -> None:
        """‹: eine Woche (bzw. einen Monat) in die Vergangenheit."""
        if self.mode == "month":
            self.month_offset -= 1
            self.refresh()
            return
        self._goto_offset(self.offset - 7)

    def scroll_forward(self) -> None:
        """›: eine Woche (bzw. einen Monat) Richtung Gegenwart, nie in die Zukunft."""
        if self.mode == "month":
            if self.month_offset < 0:
                self.month_offset += 1
                self.refresh()
            return
        self._goto_offset(min(self.offset + 7, 0))

    def jump_to_current(self) -> None:
        """Springt zur aktuellen Woche bzw. zum aktuellen Monat (Klick auf den Titel)."""
        if self.mode == "month":
            if self.month_offset != 0:
                self.month_offset = 0
                self.refresh()
            return
        if self.offset != 0:
            self._goto_offset(0)

    def show_week_of(self, d: date) -> None:
        """Wechselt in den Wochenmodus und zeigt die ISO-Woche von ``d``."""
        today = datetime.now().date()
        this_monday = today - timedelta(days=today.weekday())
        offset = min(0, ((d - timedelta(days=d.weekday())) - this_monday).days)
        self.set_mode("week", refresh=False)
        self._goto_offset(offset, force_refresh=True)

    def _goto_offset(self, new_offset: int, force_refresh: bool = False) -> None:
        """Woche wechseln und das Datumsfeld mitziehen (gleicher Wochentag,
        höchstens heute) — so zeigen Woche, Tagesliste und Statusleiste immer
        dieselbe KW."""
        if new_offset == self.offset and not force_refresh:
            return
        self.offset = new_offset
        app = self.app
        today = datetime.now().date()
        current = parse_ui_date(app.date_entry.get()) or today
        monday = today - timedelta(days=today.weekday()) + timedelta(days=new_offset)
        target = min(monday + timedelta(days=current.weekday()), today)
        # set_view_date läuft über den regulären Datumspfad (_on_date_changed →
        # sync_to_date + _force_date_refresh, das die sichtbare Kachel neu zeichnet).
        if not app.set_view_date(target) or not self.active:
            self.refresh()

    def sync_to_date(self, d) -> bool:
        """Zeigt die ISO-Woche bzw. den Monat, der ``d`` enthält (Zukunft → aktuell).

        Hält Wochenansicht und Datumsfeld zusammen: wer im Hauptfenster auf
        den 26.05. springt, sieht beim Öffnen der Woche KW 22 statt der
        aktuellen. Rückgabe: True, wenn sich Woche oder Monat geändert hat.
        """
        today = datetime.now().date()
        this_monday = today - timedelta(days=today.weekday())
        target_monday = d - timedelta(days=d.weekday())
        new_offset = min(0, (target_monday - this_monday).days)
        new_month = min(0, (d.year * 12 + d.month) - (today.year * 12 + today.month))
        changed = new_offset != self.offset or new_month != self.month_offset
        self.offset = new_offset
        self.month_offset = new_month
        return changed

    def shows_current(self) -> bool:
        """True, wenn die angezeigte Woche/der Monat heute enthält (Live-Refresh)."""
        return (self.month_offset if self.mode == "month" else self.offset) == 0

    def _shown_month(self) -> tuple[int, int]:
        today = datetime.now().date()
        idx = today.year * 12 + (today.month - 1) + self.month_offset
        return idx // 12, idx % 12 + 1

    # ------------------------------------------------------------------
    # Filter (Klick auf ein Projekt in der Legende)
    # ------------------------------------------------------------------
    def toggle_filter(self, project: str) -> None:
        """Klick auf ein Legenden-Projekt: nur dieses zeigen; erneut = alle."""
        self.filter_project = None if self.filter_project == project else project
        self.refresh()

    # ------------------------------------------------------------------
    # Übertragen-Status (Wochen-Button) + Tages-Klick
    # ------------------------------------------------------------------
    def _transfer_toggle(self, items: list[tuple[str, str]], scope_label: str, confirm_reset: bool = False) -> None:
        """Toggelt den Übertragen-Status für ``items`` = [(project, date_iso)].

        Zielzustand: sind bereits **alle** Einträge übertragen, wird
        zurückgesetzt, sonst gesetzt (selbstkorrigierend bei Mischzuständen).
        Wirkt auf genau die sichtbaren Paare — bei aktivem Projektfilter also
        nur auf das gefilterte Projekt (»what you see is what you check«).

        ``confirm_reset``: Rückfrage vor dem Zurücksetzen (Wochen-Button) —
        das löscht auch einzeln gesetzte Marker samt ursprünglichem
        Übertragungsdatum unwiderruflich. Setzen bleibt immer dialogfrei.
        """
        app = self.app
        if not app.db_conn or not items:
            return
        name = app._get_name_silent()
        if not name:
            return
        # Getippte Notiz sichern — der Toggle lädt das Notizfeld weiter unten neu.
        app._flush_pending_note()
        # Zustand frisch aus der DB lesen (nicht aus dem letzten Render).
        dates = sorted({d for _, d in items})
        meta = get_daily_meta_for_range(app.db_conn, name, dates)
        target = not all(meta.get((p, d), {}).get("transferred") for p, d in items)
        if not target and confirm_reset:
            noun = "Eintrag" if len(items) == 1 else "Einträge"
            if not messagebox.askyesno(
                "Übertragen zurücksetzen",
                f"{scope_label}: {len(items)} {noun} auf »offen« zurücksetzen?\n\n"
                "Auch einzeln gesetzte Marker gehen dabei samt ihrem "
                "Übertragungsdatum verloren.",
            ):
                return
        today_iso = datetime.now().date().strftime("%Y-%m-%d")
        changed = set_daily_transferred_bulk(
            app.db_conn, name, items, target, transferred_at=(today_iso if target else None)
        )
        verb = "als übertragen markiert" if target else "auf offen zurückgesetzt"
        noun = "Eintrag" if changed == 1 else "Einträge"
        app.write(f"{scope_label}: {changed} {noun} {verb}.")
        # Tagesliste + Haupt-Checkbox nachziehen (falls Datum/Projekt betroffen).
        app.update_db_content()
        app._load_note()
        self.refresh()

    def _on_week_transfer(self) -> None:
        scope = f"KW {self._week_kw}" + (f" · {self.filter_project}" if self.filter_project else "")
        self._transfer_toggle(list(self._week_items), scope, confirm_reset=True)

    def _on_cell_click(self, col: int) -> None:
        """Klick in eine Tageszelle → Übertragen-Ansicht dieses Tages (kein Toggle)."""
        # <Button-1> ist spezifischer als das <ButtonPress> der Tooltips —
        # deren Hide feuert daher nicht von selbst.
        self._cell_tips[col]._hide()
        for tip in self._seg_tips:
            tip._hide()
        d = self._cell_dates[col]
        if d is not None:
            self.app.open_transfer_view(d)

    def _on_cell_menu(self, col: int, event) -> None:
        """Rechtsklick in eine Tageszelle → Abwesenheit eintragen/entfernen."""
        self._cell_tips[col]._hide()
        for tip in self._seg_tips:
            tip._hide()
        d = self._cell_days[col]
        if d is not None:
            show_absence_menu(self.app, self.frame, event, d, self._absences.get(d.strftime("%Y-%m-%d")))

    # ------------------------------------------------------------------
    # Projektfarben (persistiert in config['project_colors'])
    # ------------------------------------------------------------------
    def _ensure_project_colors(self, projects) -> dict[str, str]:
        """Liefert stabile, laufübergreifende Farben für alle ``projects``.

        Die Zuordnung wird in ``config['project_colors']`` persistiert. Neue
        Projekte erhalten die Palettenfarbe, die unter den bereits zugewiesenen
        am seltensten vorkommt (maximiert Unterscheidbarkeit; erst ab >10
        Projekten sind Wiederholungen unvermeidbar). ``save_config`` (mit
        fsync!) läuft höchstens **einmal** pro Aufruf und nur, wenn tatsächlich
        neue Projekte zugewiesen wurden — nicht mitten im Rendern pro Projekt.
        """
        mapping = self.app.config.get("project_colors")
        if not isinstance(mapping, dict):
            mapping = {}
            self.app.config["project_colors"] = mapping
        result: dict[str, str] = {}
        changed = False
        for name in projects:
            if not name:
                result[name] = WEEK_PROJECT_COLORS[0]
                continue
            existing = mapping.get(name)
            if existing in WEEK_PROJECT_COLORS:
                result[name] = existing
                continue
            # Seltenste Palettenfarbe wählen (stabile Reihenfolge bei Gleichstand).
            usage = {c: 0 for c in WEEK_PROJECT_COLORS}
            for c in mapping.values():
                if c in usage:
                    usage[c] += 1
            chosen = min(WEEK_PROJECT_COLORS, key=lambda c: (usage[c], WEEK_PROJECT_COLORS.index(c)))
            mapping[name] = chosen
            result[name] = chosen
            changed = True
        if changed:
            try:
                save_config(self.app.config)
            except OSError as e:  # noqa: BLE001
                logger.warning("Projektfarben konnten nicht gespeichert werden: %s", e)
        return result

    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------
    def refresh(self) -> None:
        """Zeichnet je nach Modus die Kalenderwoche oder die Monatsübersicht."""
        if self.mode == "month":
            year, month = self._shown_month()
            fp = self.filter_project
            self._title_label.config(text=f"{MONTHS_DE[month - 1]} {year}" + (f" · {fp}" if fp else ""))
            state = "normal" if self.month_offset < 0 else "disabled"
            self._btn_forward.configure(state=state, fg="#000080" if state == "normal" else "#B0B0B0")
            self.month_view.refresh(year, month)
            return
        self._refresh_week()

    def _clear_week(self) -> None:
        # Vorherige Inhalte je Tag + Legende löschen; Zell-Tooltips leeren
        # (leerer Text = kein Popup), statt neue Instanzen zu binden.
        for cell, tip in zip(self._day_frames, self._cell_tips, strict=True):
            tip.set_text("")
            tip.blockers.clear()
            for child in cell.winfo_children():
                child.destroy()
        self._seg_tips = []
        self._cell_dates = [None] * 7
        self._cell_days = [None] * 7
        self._absences = {}
        for frame in (self._legend_frame, self._summary_frame):
            for child in frame.winfo_children():
                child.destroy()
        # Bis zum erfolgreichen Render gibt es nichts zu markieren.
        self._week_items = []
        self._btn_transfer.configure(state="disabled", text="✓ Woche", fg="#B0B0B0")

    def _refresh_week(self) -> None:
        """Kalenderwoche (Mo–So) als gestapelte, projektweise eingefärbte Balken.

        Standardmäßig alle Projekte mit stabiler Projektfarbe; Klick auf ein
        Projekt in der Legende filtert auf dieses. Wochenende/Feiertag werden
        über Datumsfarbe und Zellhintergrund kodiert, die Balkenfarbe steht
        für das Projekt.
        """
        app = self.app
        self._clear_week()
        if not app.db_conn:
            return
        name = app._get_name_silent()
        if not name:
            return
        # Kalenderwoche Mo–So statt rollierendem 7-Tage-Fenster: so decken
        # KW-Titel, „✓ Woche" und die Legendensummen genau die ISO-Woche ab
        # (konsistent mit dem KW-Report im Dashboard und dem Übertragen-
        # Workflow). Zukünftige Tage der laufenden Woche sind schlicht leer.
        now = datetime.now()
        today = now.date()
        monday = today - timedelta(days=today.weekday()) + timedelta(days=self.offset)
        end_date = monday + timedelta(days=6)
        try:
            # Ein DB-Scan; laufende Sitzung (heute) inkl., jeder (Projekt, Tag)-
            # Wert minutengenau gerundet — Σ entspricht immer der Summe der
            # angezeigten H:MM-Zellen (Firmensystem-Abgleich, ±1-min-Falle).
            hours = load_rounded_hours(app, name, monday, end_date)
        except Exception as e:  # noqa: BLE001
            logger.warning("Wochenansicht konnte nicht berechnet werden: %s", e)
            return
        isos = [(monday + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7)]
        days_all = [(iso, hours.get(iso, {})) for iso in isos]
        fp = self.filter_project
        days = [(iso, {p: h for p, h in by.items() if p == fp}) for iso, by in days_all] if fp else days_all

        # Titel und Navigation aktualisieren.
        kw = end_date.isocalendar()[1]
        self._week_kw = kw
        self._title_label.config(text=f"KW {kw} · {fp}" if fp else f"Zeitmaschine · KW {kw}")
        if self.offset < 0:
            self._btn_forward.configure(state="normal", fg="#000080")
        else:
            self._btn_forward.configure(state="disabled", fg="#B0B0B0")

        day_totals = [sum(by_proj.values()) for _, by_proj in days]
        max_hours = max(max(day_totals, default=0.0), 1.0)
        bar_blocks_max = 14

        # Distinkte, laufübergreifend stabile Farbe je Projekt. Die Zuordnung
        # hängt NUR am Projektnamen (persistiert in der Config), nicht an der
        # Wochenzusammensetzung — sonst springen Farben zwischen Wochen.
        week_projects = sorted({p for _, by_proj in days_all for p in by_proj} | ({fp} if fp else set()))
        color_map = self._ensure_project_colors(week_projects)

        # Notiz + Übertragungs-Status je Projekt/Tag für die 7 Tage (ein Batch-Query).
        meta_map = get_daily_meta_for_range(app.db_conn, name, [iso for iso, _ in days])
        # Abwesenheiten der Woche (ein Query): Zell-Label + angepasstes Soll.
        self._absences = get_absences_for_range(app.db_conn, name, monday, end_date, with_note=True)

        for col, (iso_date, by_proj) in enumerate(days):
            self._render_day(col, iso_date, by_proj, meta_map, color_map, max_hours, bar_blocks_max, today)

        # Wochen-Button: aktiv sobald die (sichtbare) Woche Zeiten hat; Label
        # spiegelt die Aktion (✓ = markieren, ↺ = alles übertragen → zurücknehmen).
        self._week_items = [(p, iso) for iso, by_proj in days for p in by_proj]
        scope = f"»{fp}« in KW {kw}" if fp else f"KW {kw}"
        self._transfer_tip.set_text(
            f"Alle sichtbaren Zeiten ({scope}) als »ins Firmensystem übertragen« markieren bzw. zurücksetzen"
        )
        if self._week_items:
            week_done = all(meta_map.get((p, iso), {}).get("transferred") for p, iso in self._week_items)
            self._btn_transfer.configure(state="normal", fg="#666666", text=("↺ Woche" if week_done else "✓ Woche"))

        self._render_legend(days_all, week_projects, color_map)
        self._render_summary(days, today, now)

    def _render_day(self, col, iso_date, by_proj, meta_map, color_map, max_hours, bar_blocks_max, today) -> None:
        app = self.app
        cell = self._day_frames[col]
        cell_tip = self._cell_tips[col]
        try:
            d = datetime.strptime(iso_date, "%Y-%m-%d").date()
        except ValueError:
            return
        weekday = d.weekday()  # 0=Mo, 6=So
        is_today = d == today
        h_country = app.config.get("holiday_country", "DE") or "DE"
        h_subdiv = app.config.get("holiday_subdiv", "") or None
        if is_holiday(d, country=h_country, subdiv=h_subdiv):
            date_fg = "#CC4444"
        elif weekday >= 5:
            date_fg = "#888888"
        else:
            date_fg = "#000000"

        # Heute-Marker: leicht hellerer Hintergrund + sunken bevel
        cell_bg = "#E8E8E8" if is_today else _BG
        cell.configure(bg=cell_bg, relief="sunken" if is_today else "flat", borderwidth=1 if is_today else 0)
        clickable = d <= today
        cursor = "hand2" if clickable else ""
        cell.configure(cursor=cursor)
        self._cell_dates[col] = d if clickable else None
        self._cell_days[col] = d
        absence = self._absences.get(iso_date)

        day_total = sum(by_proj.values())
        # ✓ = Statusmarke: Tag hat Zeiten und alle Projekte sind übertragen.
        day_transferred = bool(by_proj) and all(meta_map.get((p, iso_date), {}).get("transferred") for p in by_proj)

        def _child(widget):
            widget.pack(side="top")
            widget.bind("<Button-1>", lambda _e, c=col: self._on_cell_click(c))
            widget.bind("<Button-3>", lambda e, c=col: self._on_cell_menu(c, e))
            return widget

        # Wochentag (bold), Datum, Tagessumme — teilen sich den Zell-Tooltip.
        own: list = [
            _child(Label(cell, text=_WDAY_DE[weekday], bg=cell_bg, fg=date_fg, font=("MS Sans Serif", 8, "bold"))),
            _child(Label(cell, text=d.strftime("%d.%m"), bg=cell_bg, fg=date_fg, font=("MS Sans Serif", 8))),
        ]
        if absence:
            own.append(
                _child(Label(cell, text=absence_label(absence), bg=cell_bg, fg=ABSENCE_FG, font=("MS Sans Serif", 7)))
            )
        if day_total == 0.0:
            if not absence:
                own.append(_child(Label(cell, text="—", bg=cell_bg, fg="#888888", font=("MS Sans Serif", 8, "bold"))))
        else:
            total_text = app._fmt_hours_hm(day_total) + (" ✓" if day_transferred else "")
            own.append(
                _child(
                    Label(
                        cell,
                        text=total_text,
                        bg=cell_bg,
                        fg=("#008000" if day_transferred else date_fg),
                        font=("MS Sans Serif", 8, "bold"),
                    )
                )
            )
        for w in own:
            w.configure(cursor=cursor)
            attach_tip(w, cell_tip)

        # Gestapelte, projektweise eingefärbte Block-Segmente (größtes oben).
        tooltip_lines = [f"{_WDAY_DE[weekday]} {d.strftime('%d.%m')}: {app._fmt_hours_hm(day_total)}"]
        if absence:
            note = absence[2] if len(absence) > 2 else ""
            tooltip_lines.append(f"Abwesend: {absence_label(absence)}" + (f" ({note})" if note else ""))
        for proj, hrs in sorted(by_proj.items(), key=lambda kv: (-kv[1], kv[0])):
            meta = meta_map.get((proj, iso_date), {})
            note = meta.get("note", "")
            transferred = bool(meta.get("transferred"))
            n_blocks = max(1, int(round((hrs / max_hours) * bar_blocks_max)))
            # Übertragen = schraffiert (▒), offen = solide (█); Projektfarbe bleibt.
            block_char = "▒" if transferred else "█"
            seg = _child(
                Label(
                    cell,
                    text="\n".join([block_char] * n_blocks),
                    bg=cell_bg,
                    # Fallback über resolve_project_color: identische Auflösung
                    # wie der Farbbalken der Tagesliste.
                    fg=color_map.get(proj) or resolve_project_color(app.config, proj),
                    font=("Courier New", 7),
                    cursor=cursor,
                )
            )
            # Hover über den Balken: Projektname + getrackte Zeit + Status + Notiz.
            seg_tip = f"{proj}: {app._fmt_hours_hm(hrs)} ({_WDAY_DE[weekday]} {d.strftime('%d.%m')})"
            line = f"  {proj}: {app._fmt_hours_hm(hrs)}"
            if transferred:
                at = meta.get("transferred_at")
                when = ""
                if at:
                    try:
                        when = " am " + datetime.strptime(at, "%Y-%m-%d").strftime("%d.%m.%Y")
                    except ValueError:
                        when = ""
                seg_tip += f"\n✓ übertragen{when}"
                line += f" [übertragen{when}]"
            if note:
                seg_tip += f"\nNotiz: {note}"
                # Kompaktzeile bleibt einzeilig — Umbrüche der Notiz flatten.
                line += " — " + " · ".join(note.splitlines())
            self._seg_tips.append(_ToolTip(seg, seg_tip))
            # Über dem Segment schweigt der Zell-Tooltip (nur EIN Popup).
            cell_tip.blockers.add(str(seg))
            tooltip_lines.append(line)
        if clickable:
            tooltip_lines.append("Klick: Übertragen-Ansicht für diesen Tag")
        tooltip_lines.append("Rechtsklick: Abwesenheit eintragen/entfernen")
        cell_tip.set_text("\n".join(tooltip_lines))

    def _render_legend(self, days_all, week_projects, color_map) -> None:
        """Legende: Farbsymbol + Projekt + Wochensumme; Klick filtert.

        Summen aus den bereits geladenen (minutengerundeten) Tagesdaten — kein
        zusätzlicher DB-Zugriff. Passt nicht alles in die Zeile, fallen die
        kleinsten Projekte weg (»+n« mit Tooltip); das gefilterte Projekt
        bleibt immer sichtbar, damit der Filter per Klick lösbar ist.
        """
        if not week_projects:
            return
        app = self.app
        fp = self.filter_project
        proj_totals: dict[str, float] = {p: 0.0 for p in week_projects}
        for _iso, by_proj in days_all:
            for p, h in by_proj.items():
                proj_totals[p] = proj_totals.get(p, 0.0) + h
        texts = {p: f"█ {p} {app._fmt_hours_hm(proj_totals[p]).removesuffix(' h')}" for p in week_projects}
        # Priorität für die Kürzung: Filterprojekt, dann nach Wochensumme.
        by_rank = sorted(week_projects, key=lambda p: (p != fp, -proj_totals[p], p))
        avail = self.content_width()
        n = fit_count(
            [texts[p] for p in by_rank], self._legend_font, avail, reserve=text_width(self._legend_font, "+99") + 8
        )
        shown = set(by_rank[:n])
        hidden = [p for p in by_rank if p not in shown]
        for proj in week_projects:
            if proj not in shown:
                continue
            color = color_map.get(proj) or resolve_project_color(app.config, proj)
            lbl = Label(
                self._legend_frame,
                text=texts[proj],
                bg=_BG,
                # Bei aktivem Filter sind die übrigen Projekte ausgegraut.
                fg=color if (fp is None or proj == fp) else "#909090",
                font=("MS Sans Serif", 8, "bold"),
                cursor="hand2",
                relief="sunken" if proj == fp else "flat",
                borderwidth=1 if proj == fp else 0,
            )
            lbl.pack(side="left", padx=(0, 8))
            lbl.bind("<Button-1>", lambda _e, p=proj: self.toggle_filter(p))
            _ToolTip(
                lbl,
                "Klick: wieder alle Projekte zeigen" if proj == fp else "Klick: Woche auf dieses Projekt filtern",
            )
        if hidden:
            more = Label(self._legend_frame, text=f"+{len(hidden)}", bg=_BG, fg="#404040", font=("MS Sans Serif", 8))
            more.pack(side="left")
            _ToolTip(more, "\n".join(f"{p}: {app._fmt_hours_hm(proj_totals[p])}" for p in sorted(hidden)))

    def _render_summary(self, days, today, now) -> None:
        """Rechtsbündige Zeile »Σ … h · Soll … h · Saldo … h« (Soll/Saldo nur ungefiltert).

        Soll zählt bis heute (Zukunft = 0) und heute erst nach Feierabend bzw.
        bei erreichtem Tagessoll (``effective_target``) — sonst stünde der
        Saldo den ganzen Tag im Minus. Urlaub/Krank senken das Soll.
        """
        app = self.app
        total = sum(h for _iso, by_proj in days for h in by_proj.values())
        soll = 0.0
        ist = 0.0
        if self.filter_project is None:
            for iso, by_proj in days:
                d = datetime.strptime(iso, "%Y-%m-%d").date()
                if d <= today:
                    day_ist = sum(by_proj.values())
                    soll += effective_target(d, day_ist, app.config, now, self._absences.get(iso))
                    ist += day_ist
        font = ("MS Sans Serif", 8, "bold")
        if soll > 0:
            diff = ist - soll
            saldo = Label(
                self._summary_frame,
                text=f"Saldo {fmt_signed_hm(diff)}",
                bg=_BG,
                fg=GREEN if round(diff * 60) >= 0 else RED,
                font=font,
            )
            saldo.pack(side="right")
            soll_lbl = Label(
                self._summary_frame, text=f" · Soll {fmt_hours_hm(soll)} · ", bg=_BG, fg="#404040", font=font
            )
            soll_lbl.pack(side="right")
            tip = _ToolTip(
                saldo,
                "Soll bis heute laut Einstellungen › Erfassung (Feiertage = 0,\n"
                "Urlaub/Krank abgezogen). Heute geht erst nach Ende des\n"
                "Arbeitszeitfensters oder bei erreichtem Tagessoll\n"
                "in den Saldo ein. Ist inkl. laufender Sitzung.",
            )
            attach_tip(soll_lbl, tip)
        if total > 0 or soll > 0:
            Label(self._summary_frame, text=f"Σ {app._fmt_hours_hm(total)}", bg=_BG, fg="#404040", font=font).pack(
                side="right"
            )
