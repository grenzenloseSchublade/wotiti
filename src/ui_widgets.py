"""Kleine, wiederverwendbare UI-Bausteine (tkinter), geteilt von App und WeekView."""

import contextlib
import sys
from tkinter import END, Label, TclError, Toplevel

# Farbpalette für die Projekt-Farbcodierung in der Wochenansicht. Distinkte,
# kräftige Farben; die Zuordnung erfolgt stabil über den Projektnamen.
WEEK_PROJECT_COLORS = [
    "#000080",
    "#008000",
    "#800000",
    "#808000",
    "#800080",
    "#008080",
    "#D2691E",
    "#0000FF",
    "#C00000",
    "#006666",
]


def project_color(name: str) -> str:
    """Liefert eine stabile (laufübergreifend gleiche) Farbe für einen Projektnamen."""
    if not name:
        return WEEK_PROJECT_COLORS[0]
    idx = sum(ord(c) for c in name) % len(WEEK_PROJECT_COLORS)
    return WEEK_PROJECT_COLORS[idx]


def resolve_project_color(config, name: str) -> str:
    """Löst die Anzeigefarbe eines Projekts auf: config-Farbe zuerst, sonst Hash.

    Persistierte Zuordnung aus ``config['project_colors']`` hat Vorrang,
    Fallback ist die stabile Hash-Farbe (:func:`project_color`). Tagesliste
    (Farbbalken) und Wochenansicht (Segmente/Legende) MÜSSEN beide über diesen
    Helper auflösen — nur so zeigt dasselbe Projekt in beiden Pfaden garantiert
    dieselbe Farbe, auch ohne persistierte config-Farbe.
    """
    colors = config.get("project_colors") if isinstance(config, dict) else None
    color = colors.get(name) if isinstance(colors, dict) else None
    return color or project_color(name)


# ---------------------------------------------------------------------------
# Wort-Navigation für Text-Widgets
# ---------------------------------------------------------------------------


def _word_pos(w, back: bool) -> str:
    """Index des vorherigen Wortanfangs bzw. der nächsten Wortgrenze.

    Nutzt Tks eigene Prozeduren (native Wort-Semantik inkl. Satzzeichen);
    Index-Arithmetik mit ``wordstart``/``wordend`` nur als Fallback, da sie
    auf Whitespace/Satzzeichen ungenau ist.
    """
    try:
        if back:
            return str(w.tk.call("tk::TextPrevPos", w._w, "insert", "tcl_startOfPreviousWord"))
        return str(w.tk.call("tk::TextNextWord", w._w, "insert"))
    except TclError:
        return w.index("insert -1c wordstart" if back else "insert wordend")


def _word_jump(w, back: bool) -> str:
    w.mark_set("insert", _word_pos(w, back))
    w.tag_remove("sel", "1.0", END)
    w.see("insert")
    return "break"


def _word_select(w, back: bool) -> str:
    # Übernimmt das Anchor-Handling der nativen Shift-Navigation.
    with contextlib.suppress(TclError):
        w.tk.call("tk::TextKeySelect", w._w, _word_pos(w, back))
    return "break"


def _delete_word(w, back: bool) -> str:
    pos = _word_pos(w, back)
    if back:
        w.delete(pos, "insert")
    else:
        w.delete("insert", pos)
    return "break"


def _select_all(w, _event=None) -> str:
    w.tag_remove("sel", "1.0", END)
    w.tag_add("sel", "1.0", "end-1c")
    w.mark_set("insert", "end-1c")
    return "break"


def bind_word_navigation(text_widget) -> None:
    """Explizite Wort-Navigation für ein Text-Widget.

    Die Tk-Klassenbindings für Strg+Pfeil greifen je nach Desktop/WM nicht
    zuverlässig (globale Shortcuts können die Events schlucken). Widget-
    Bindings feuern vor Klasse und ``all`` und machen das Verhalten mit
    ``"break"`` deterministisch — der globale Datums-Shortcut (Strg+Pfeil,
    ``bind_all``) bleibt dadurch garantiert außen vor. Strg+A überschreibt
    zudem den Tk-Default „Zeilenanfang" mit „alles markieren".
    """
    w = text_widget
    w.bind("<Control-Left>", lambda e: _word_jump(w, back=True))
    w.bind("<Control-Right>", lambda e: _word_jump(w, back=False))
    w.bind("<Control-Shift-Left>", lambda e: _word_select(w, back=True))
    w.bind("<Control-Shift-Right>", lambda e: _word_select(w, back=False))
    w.bind("<Control-BackSpace>", lambda e: _delete_word(w, back=True))
    w.bind("<Control-Delete>", lambda e: _delete_word(w, back=False))
    w.bind("<Control-a>", lambda e: _select_all(w))
    # Bei aktivem Caps Lock liefert die A-Taste Keysym 'A' — ohne diese
    # Zusatzbindung wäre Strg+A dann wirkungslos (Tk-Idiom, vgl. tk.tcl).
    w.bind("<Control-A>", lambda e: _select_all(w))


# Modifier-Bits im Tk-Event-State: Strg ist überall 0x4; Alt ist unter
# Windows 0x20000 (0x8 = Mod1 ist dort NumLock — darf NICHT als Alt gelten,
# sonst wäre die Schnellwahl bei eingeschaltetem NumLock tot), unter X11 Mod1.
_STATE_CONTROL = 0x4
_STATE_ALT = 0x20000 if sys.platform.startswith("win") else 0x8


def bind_type_ahead(combo, on_select) -> None:
    """Buchstaben-Schnellwahl für eine readonly-Combobox (Win32-Dropdown-Liste).

    Ein Buchstabe/eine Ziffer wählt den nächsten Eintrag, der damit beginnt
    (Groß-/Kleinschreibung egal; erneutes Drücken springt zyklisch zum
    nächsten Treffer) und ruft danach ``on_select()`` — derselbe Handler wie
    bei einer Mausauswahl. Tasten mit Strg/Alt bleiben unangetastet, damit
    globale Shortcuts (Strg+S, Strg+1..9, Alt+Menü) weiter greifen.
    """

    def _on_key(event):
        if event.state & (_STATE_CONTROL | _STATE_ALT):
            return None
        ch = event.char or ""
        if len(ch) != 1 or not ch.isalnum():
            return None
        try:
            if str(combo.cget("state")) == "disabled":
                return None
            values = [str(v) for v in combo.tk.splitlist(combo.cget("values"))]
        except TclError:
            return None
        current = combo.get()
        start = values.index(current) + 1 if current in values else 0
        needle = ch.casefold()
        for i in range(len(values)):
            candidate = values[(start + i) % len(values)]
            if candidate[:1].casefold() == needle:
                if candidate != current:
                    combo.set(candidate)
                    on_select()
                break
        return "break"

    combo.bind("<KeyPress>", _on_key, add="+")


class _ToolTip:
    """Lightweight hover tooltip for any tkinter widget.

    Instanzen sind wiederverwendbar: ``set_text`` ändert den Text nachträglich,
    ohne neue Event-Bindings anzulegen — wichtig für langlebige Widgets, die
    bei jedem Refresh neuen Tooltip-Text bekommen (sonst akkumulieren die
    ``add="+"``-Bindings unbegrenzt).
    """

    _DELAY_MS = 400

    def __init__(self, widget, text: str):
        self._widget = widget
        self._text = text
        self._tw = None
        self._label = None
        self._after_id = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")

    def set_text(self, text: str) -> None:
        """Ändert den Tooltip-Text; leerer Text deaktiviert das Popup.

        Ein gerade offenes Popup wird mit aktualisiert bzw. geschlossen —
        sonst zeigt es beim 30-s-Auto-Refresh der Wochenansicht veraltete Werte.
        """
        self._text = text
        if self._tw is None:
            return
        if not text:
            self._hide()
        elif self._label is not None:
            self._label.config(text=text)

    def _schedule(self, _event=None):
        self._cancel()
        self._after_id = self._widget.after(self._DELAY_MS, self._show)

    def _cancel(self):
        if self._after_id:
            self._widget.after_cancel(self._after_id)
            self._after_id = None

    def _show(self, _event=None):
        self._after_id = None
        # Widget kann zwischen Hover und Ablauf der 400 ms zerstört worden sein
        # (Refresh baut Segment-Labels neu) — dann still nichts anzeigen.
        if self._tw or not self._text or not self._widget.winfo_exists():
            return
        # Position am Mauszeiger statt am Widget: bei breiten Widgets
        # (Tagesliste, Notizfeld) säße die Box sonst weit vom Cursor entfernt.
        # Versatz groß genug, dass der Cursor die Box nicht überdeckt.
        x = self._widget.winfo_pointerx() + 12
        y = self._widget.winfo_pointery() + 16
        self._tw = tw = Toplevel(self._widget)
        tw.wm_overrideredirect(True)
        tw.wm_geometry(f"+{x}+{y}")
        self._label = Label(
            tw,
            text=self._text,
            bg="#FFFFE0",
            fg="black",
            font=("MS Sans Serif", 9),
            relief="solid",
            borderwidth=1,
            padx=4,
            pady=2,
            wraplength=320,
        )
        self._label.pack()
        # Bildschirmrand-Klemmung: läuft die Box rechts/unten hinaus, auf die
        # jeweils andere Seite des Cursors klappen.
        tw.update_idletasks()
        if x + tw.winfo_reqwidth() > self._widget.winfo_screenwidth():
            x = max(0, self._widget.winfo_pointerx() - tw.winfo_reqwidth() - 12)
        if y + tw.winfo_reqheight() > self._widget.winfo_screenheight():
            y = max(0, self._widget.winfo_pointery() - tw.winfo_reqheight() - 16)
        tw.wm_geometry(f"+{x}+{y}")

    def _hide(self, _event=None):
        self._cancel()
        if self._tw:
            self._tw.destroy()
            self._tw = None
            self._label = None
