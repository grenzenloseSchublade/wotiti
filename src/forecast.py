"""Wochenprognose: erwartete Stunden je Tag und Projekt (reine Funktionen).

Methode (bewusst einfach und erklärbar):

* Grundlage sind die letzten ``WINDOW_WEEKS`` (8) **abgeschlossenen**
  ISO-Wochen vor der aktuellen Woche — ein einziger DB-Scan (siehe
  :func:`load_history`).
* Je Wochentag (Mo–So) ist die Prognose der **Median** der Tagessummen
  dieses Wochentags. Ausgeschlossen werden:

  - Feiertage (laut Feiertags-Region der Einstellungen),
  - Tage mit eingetragener Abwesenheit (Urlaub/Krank/Frei, auch halbe Tage),
  - Arbeitstage (Soll > 0) mit 0 h **ohne** Abwesenheit — das ist vergessene
    Erfassung (unbekannte Daten), kein Urlaub. Sie werden gezählt
    (``forgotten``) und im Dialog als »n Tage ohne Eintrag ignoriert«
    genannt.

  Tage mit Soll 0 (z. B. Sa/So) zählen dagegen **auch mit 0 h** — sonst
  würde ein einziger gearbeiteter Samstag zur Regel. Der Median ist damit
  0, solange nicht an den meisten dieser Tage gearbeitet wurde.
* Weniger als ``MIN_SAMPLES`` Stichproben → Rückfall auf das Soll des Tages
  (``method == "soll"``, »zu wenig Daten«).
* Projekt-Aufteilung: Tagesprognose × mittlerer Anteil je Projekt an den
  belegten Stichtagen dieses Wochentags (beim Soll-Rückfall: Anteile über
  das ganze Fenster).
* Feiertage und ganztägige Abwesenheiten in der Zielwoche: Prognose 0 h;
  ein halber Abwesenheitstag halbiert die Prognose. Das Soll der Woche ist
  um Urlaub/Krank gekürzt (``frei`` = Gleittag lässt das Soll stehen).
* Aktuelle Woche: vergangene Tage zählen mit ihrem Ist, heute mit
  ``max(Ist, Prognose)``, kommende Tage mit der Prognose → erwartete
  Wochensumme und erwarteter Saldo gegen das Soll.
"""

from __future__ import annotations

from datetime import date, timedelta
from statistics import median

from utils import absence_label, effective_day_target, is_holiday, target_hours_for

WINDOW_WEEKS = 8
MIN_SAMPLES = 3

WEEKDAYS = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")


def week_monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def history_days(today: date, weeks: int = WINDOW_WEEKS) -> list[date]:
    """Alle Tage der ``weeks`` abgeschlossenen ISO-Wochen vor ``today``s Woche
    plus die laufende Woche bis einschließlich ``today``."""
    first = week_monday(today) - timedelta(weeks=weeks)
    return [first + timedelta(days=i) for i in range((today - first).days + 1)]


def load_history(conn, name: str, today: date, weeks: int = WINDOW_WEEKS) -> dict[date, dict[str, float]]:
    """``{Tag: {Projekt: Stunden}}`` für :func:`history_days` — EIN DB-Scan."""
    from db_helper import compute_last_n_days_hours_by_project  # noqa: PLC0415

    days = history_days(today, weeks)
    rows = compute_last_n_days_hours_by_project(conn, name, n=len(days), end_date=today)
    return {date.fromisoformat(iso): hours for iso, hours in rows}


def _is_holiday(d: date, cfg: dict) -> bool:
    return is_holiday(d, country=cfg.get("holiday_country") or "DE", subdiv=cfg.get("holiday_subdiv") or None)


def _mean_shares(days: list[dict[str, float]]) -> dict[str, float]:
    """Mittlerer Anteil je Projekt über Tage mit Stunden > 0 (Summe = 1)."""
    days = [d for d in days if sum(d.values()) > 0]
    if not days:
        return {}
    acc: dict[str, float] = {}
    for hours in days:
        total = sum(hours.values())
        for proj, h in hours.items():
            acc[proj] = acc.get(proj, 0.0) + h / total
    return {p: v / len(days) for p, v in acc.items()}


def weekday_stats(
    history: dict[date, dict[str, float]],
    cfg: dict,
    today: date,
    weeks: int = WINDOW_WEEKS,
    absences: dict[str, tuple] | None = None,
) -> list[dict]:
    """Je Wochentag: ``{expected, shares, samples, method, forgotten}`` aus dem Fenster.

    ``absences``: ``{YYYY-MM-DD: (kind, fraction, ...)}`` — solche Tage fallen
    aus der Stichprobe. ``forgotten``: Arbeitstage mit 0 h ohne Abwesenheit
    (ebenfalls ausgeschlossen, aber gezählt).
    """
    absences = absences or {}
    window_end = week_monday(today)  # exklusiv: laufende Woche zählt nicht
    window_start = window_end - timedelta(weeks=weeks)
    window = {d: h for d, h in history.items() if window_start <= d < window_end}
    overall_shares = _mean_shares(list(window.values()))
    stats = []
    for wd in range(7):
        totals: list[float] = []
        sample_days: list[dict[str, float]] = []
        forgotten = 0
        for d, hours in sorted(window.items()):
            if d.weekday() != wd or _is_holiday(d, cfg) or d.isoformat() in absences:
                continue
            total = sum(hours.values())
            if total <= 0 and target_hours_for(d, cfg) > 0:
                forgotten += 1  # Arbeitstag ohne Zeit und ohne Abwesenheit: vergessen
                continue
            totals.append(total)
            sample_days.append(hours)
        if len(totals) >= MIN_SAMPLES:
            stats.append(
                {
                    "expected": median(totals),
                    "shares": _mean_shares(sample_days) or overall_shares,
                    "samples": len(totals),
                    "method": "median",
                    "forgotten": forgotten,
                }
            )
        else:
            stats.append(
                {
                    "expected": None,
                    "shares": overall_shares,
                    "samples": len(totals),
                    "method": "soll",
                    "forgotten": forgotten,
                }
            )
    return stats


def _split(hours: float, shares: dict[str, float]) -> dict[str, float]:
    return {p: hours * s for p, s in shares.items() if hours * s > 0}


def build_forecast(
    history: dict[date, dict[str, float]],
    cfg: dict,
    monday: date,
    today: date,
    live: dict[str, float] | None = None,
    weeks: int = WINDOW_WEEKS,
    absences: dict[str, tuple] | None = None,
) -> dict:
    """Prognose für die ISO-Woche ab ``monday``.

    ``history``: Ausgabe von :func:`load_history` (abgeschlossene Sessions).
    ``live``: optional laufender Anteil heute ``{Projekt: Stunden}``.
    ``absences``: ``{YYYY-MM-DD: (kind, fraction, ...)}`` für Fenster und
    Zielwoche (auch geplante, z. B. Urlaub nächste Woche).

    Rückgabe::

        {monday, days: [{date, weekday, expected, by_project, samples, method,
          target, actual, actual_by_project, holiday, absence, past, is_today}],
         samples, forgotten, target_total, expected_total, actual_so_far,
         projected_total, saldo, by_project, current, enough_data}

    ``method``: ``median`` / ``soll`` (zu wenig Daten) / ``feiertag`` /
    ``abwesend`` (ganztägige Abwesenheit). ``target`` ist das um Urlaub/Krank
    gekürzte Soll. ``expected_total`` = reine Prognose der ganzen Woche;
    ``projected_total`` = Ist (Vergangenheit/heute) + Prognose der restlichen
    Tage — das ist die »erwartete« Wochensumme; ``saldo`` =
    ``projected_total - target_total``.
    """
    absences = absences or {}
    stats = weekday_stats(history, cfg, today, weeks, absences)
    live = live or {}
    days = []
    for wd in range(7):
        d = monday + timedelta(days=wd)
        st = stats[wd]
        absence = absences.get(d.isoformat())
        frac = min(1.0, float(absence[1])) if absence else 0.0
        target = effective_day_target(d, cfg, absence)
        holiday = _is_holiday(d, cfg)
        if holiday:
            expected, method = 0.0, "feiertag"
        elif frac >= 1.0:
            expected, method = 0.0, "abwesend"
        elif st["method"] == "median":
            expected, method = st["expected"] * (1.0 - frac), "median"
        else:
            expected, method = target_hours_for(d, cfg) * (1.0 - frac), "soll"
        by_project = _split(expected, st["shares"])
        past = d < today
        is_today = d == today
        actual = actual_by_project = None
        if past or is_today:
            actual_by_project = dict(history.get(d, {}))
            if is_today:
                for proj, h in live.items():
                    actual_by_project[proj] = actual_by_project.get(proj, 0.0) + h
            actual_by_project = {p: h for p, h in actual_by_project.items() if h > 0}
            actual = sum(actual_by_project.values())
        days.append(
            {
                "date": d,
                "weekday": wd,
                "expected": expected,
                "by_project": by_project,
                "samples": st["samples"],
                "method": method,
                "target": target,
                "actual": actual,
                "actual_by_project": actual_by_project,
                "holiday": holiday,
                "absence": absence,
                "past": past,
                "is_today": is_today,
            }
        )

    projected_total = 0.0
    week_by_project: dict[str, float] = {}

    def _add(hours_by_project: dict[str, float]) -> None:
        for proj, h in hours_by_project.items():
            week_by_project[proj] = week_by_project.get(proj, 0.0) + h

    for day in days:
        if day["past"]:
            projected_total += day["actual"]
            _add(day["actual_by_project"])
        elif day["is_today"]:
            rest = max(0.0, day["expected"] - day["actual"])
            projected_total += day["actual"] + rest
            _add(day["actual_by_project"])
            _add(_split(rest, stats[day["weekday"]]["shares"]))
        else:
            projected_total += day["expected"]
            _add(day["by_project"])

    target_total = sum(day["target"] for day in days)
    current = monday <= today < monday + timedelta(days=7)
    return {
        "monday": monday,
        "days": days,
        "samples": sum(st["samples"] for st in stats),
        "forgotten": sum(st["forgotten"] for st in stats),
        "target_total": target_total,
        "expected_total": sum(day["expected"] for day in days),
        "actual_so_far": sum(day["actual"] or 0.0 for day in days),
        "projected_total": projected_total,
        "saldo": projected_total - target_total,
        "by_project": dict(sorted(week_by_project.items(), key=lambda kv: -kv[1])),
        "current": current,
        "enough_data": any(st["method"] == "median" for st in stats),
    }


def weekly_project_averages(
    history: dict[date, dict[str, float]], today: date, weeks: int = WINDOW_WEEKS
) -> dict[str, float]:
    """Ø Stunden je Projekt und Woche im Fenster — gemittelt nur über Wochen
    mit Daten (neue Nutzer werden nicht künstlich verdünnt)."""
    window_end = week_monday(today)
    window_start = window_end - timedelta(weeks=weeks)
    sums: dict[str, float] = {}
    weeks_with_data: set[date] = set()
    for d, hours in history.items():
        if not (window_start <= d < window_end) or not hours:
            continue
        weeks_with_data.add(week_monday(d))
        for proj, h in hours.items():
            sums[proj] = sums.get(proj, 0.0) + h
    n = len(weeks_with_data)
    if not n:
        return {}
    return dict(sorted(((p, s / n) for p, s in sums.items()), key=lambda kv: -kv[1]))


# ---------------------------------------------------------------------------
# KI-Wochenplan (nur aggregierte Zahlen)
# ---------------------------------------------------------------------------

PLAN_SYSTEM_PROMPT = (
    "Du erstellst einen kurzen, realistischen Wochenplan für eine Arbeitszeiterfassung. "
    "Grundlage sind nur die übermittelten Zahlen (Soll, Prognose je Tag und Projekt, "
    "Durchschnitt der letzten Wochen) und ggf. Stichpunkte. Antworte auf Deutsch als "
    "Aufzählung mit einer Zeile je Arbeitstag (z. B. »- Mo: Alpha 4 h, Beta 4 h«), "
    "danach höchstens ein kurzer Hinweis. Höchstens 120 Wörter, keine Anrede, nur die "
    "genannten Projekte, nichts erfinden."
)


def _h(hours: float) -> str:
    return f"{hours:.1f}".replace(".", ",") + " h"


def _plan_day(day: dict) -> str:
    if day["holiday"]:
        return "Feiertag"
    if day["method"] == "abwesend":
        return absence_label(day["absence"])
    return _h(day["expected"])


def build_plan_prompt(
    fc: dict,
    averages: dict[str, float],
    notes: dict[str, list[str]] | None = None,
    top: int = 8,
) -> str:
    """Nutzer-Text für den KI-Wochenplan — nur Summen, keine Uhrzeiten/Namen.

    ``notes`` (``{Projekt: [Stichpunkte]}``) nur, wenn der Nutzer es wählt.
    """
    monday = fc["monday"]
    sunday = monday + timedelta(days=6)
    kw = monday.isocalendar()[1]
    lines = [f"Woche: KW {kw} ({monday:%d.%m.}–{sunday:%d.%m.%Y})"]
    shown = [
        d for d in fc["days"] if d["weekday"] < 5 or d["expected"] > 0 or d["target"] > 0 or (d["actual"] or 0) > 0
    ]
    lines.append("Soll je Tag: " + ", ".join(f"{WEEKDAYS[d['weekday']]} {_h(d['target'])}" for d in shown))
    if fc["current"]:
        done = [d for d in shown if d["actual"] is not None]
        if done:
            lines.append("Bereits erfasst: " + ", ".join(f"{WEEKDAYS[d['weekday']]} {_h(d['actual'])}" for d in done))
    lines.append(
        "Prognose je Tag: "
        + ", ".join(f"{WEEKDAYS[d['weekday']]} {_plan_day(d)}" for d in shown if d["actual"] is None or d["is_today"])
    )
    projects = list(fc["by_project"].items())[:top]
    if projects:
        lines.append("Erwartete Wochenstunden je Projekt: " + "; ".join(f"{p} {_h(h)}" for p, h in projects))
    avg = list(averages.items())[:top]
    if avg:
        lines.append("Ø letzte Wochen je Projekt: " + "; ".join(f"{p} {_h(h)}" for p, h in avg))
    lines.append(f"Soll Woche: {_h(fc['target_total'])}, erwartet: {_h(fc['projected_total'])}")
    if notes:
        lines.append("Stichpunkte der letzten 2 Wochen:")
        for proj, items in notes.items():
            lines.append(f"- {proj}: {'; '.join(items)}")
    return "\n".join(lines)


def recent_notes(conn, name: str, today: date, days: int = 14, max_chars: int = 200) -> dict[str, list[str]]:
    """Notiz-Stichpunkte der letzten ``days`` Tage je Projekt (ein Query).

    Zeilen werden entdoppelt; je Projekt höchstens ``max_chars`` Zeichen.
    """
    from db_helper import get_daily_meta_for_range  # noqa: PLC0415

    isos = [(today - timedelta(days=i)).isoformat() for i in range(days)]
    meta = get_daily_meta_for_range(conn, name, isos)
    out: dict[str, list[str]] = {}
    sizes: dict[str, int] = {}
    for (proj, _iso), m in sorted(meta.items(), key=lambda kv: kv[0][1], reverse=True):
        for line in (m.get("note") or "").splitlines():
            line = line.strip()
            if not line or line in out.get(proj, []):
                continue
            if sizes.get(proj, 0) + len(line) > max_chars:
                continue
            out.setdefault(proj, []).append(line)
            sizes[proj] = sizes.get(proj, 0) + len(line)
    return dict(sorted(out.items()))
