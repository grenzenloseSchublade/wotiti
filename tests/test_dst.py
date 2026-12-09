"""Sommer-/Winterzeit (Europe/Berlin): Dauern zählen echt vergangene Zeit.

Die DB speichert naive Wanduhr-Zeit. Am 29.03.2026 springt die Uhr 02:00 →
03:00 (Tag hat 23 h), am 25.10.2026 03:00 → 02:00 (Tag hat 25 h). Die Tests
stellen die Prozess-Zeitzone per ``TZ`` + ``time.tzset()`` um (nur POSIX).
"""

import os
import sys
import time
from datetime import date, datetime

import polars as pl
import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from db_helper import (
    _timestamp_window,
    calculate_daily_duration,
    compute_last_n_days_hours_by_project,
    create_connection,
    create_main_table,
    log_start,
    log_stop,
)
from stats_calculations import calculate_daily_project_hours
from utils import arbzg_hints, elapsed_seconds

SPRING = date(2026, 3, 29)  # 02:00 → 03:00
AUTUMN = date(2026, 10, 25)  # 03:00 → 02:00


@pytest.fixture
def berlin_tz():
    """Prozess-Zeitzone für den Test auf Europe/Berlin stellen (und zurück)."""
    if not hasattr(time, "tzset"):
        pytest.skip("time.tzset() nur auf POSIX verfügbar")
    old = os.environ.get("TZ")
    os.environ["TZ"] = "Europe/Berlin"
    time.tzset()
    try:
        # Zeitzonen-Datenbank vorhanden? Sonst wäre der Test bedeutungslos.
        if datetime(2026, 7, 1).timestamp() - datetime(2026, 1, 1).timestamp() == 181 * 86400:
            pytest.skip("Zeitzone Europe/Berlin nicht verfügbar")
        yield
    finally:
        if old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = old
        time.tzset()


@pytest.fixture
def conn(tmp_path):
    c = create_connection(str(tmp_path / "dst.db"))
    create_main_table(c)
    yield c
    c.close()


def _session(conn, start, stop, project="P", name="dst"):
    log_start(project=project, name=name, timestamp=start, conn=conn)
    log_stop(project=project, name=name, timestamp=stop, conn=conn)


def test_elapsed_seconds_across_dst(berlin_tz):
    assert elapsed_seconds(datetime(2026, 3, 29, 1, 30), datetime(2026, 3, 29, 3, 30)) == 3600
    assert elapsed_seconds(datetime(2026, 10, 25, 1, 30), datetime(2026, 10, 25, 3, 30)) == 3 * 3600
    assert elapsed_seconds(datetime(2026, 6, 1, 1, 30), datetime(2026, 6, 1, 3, 30)) == 2 * 3600


def test_session_duration_on_dst_days(berlin_tz, conn):
    """01:30–03:30 dauert am Umstellungstag im Frühjahr 1 h, im Herbst 3 h."""
    _session(conn, datetime(2026, 3, 29, 1, 30), datetime(2026, 3, 29, 3, 30))
    _session(conn, datetime(2026, 10, 25, 1, 30), datetime(2026, 10, 25, 3, 30))

    assert calculate_daily_duration("P", "dst", "29-03-2026", conn) == 3600
    assert calculate_daily_duration("P", "dst", "25-10-2026", conn) == 3 * 3600
    by_day = dict(compute_last_n_days_hours_by_project(conn, "dst", n=1, end_date=SPRING))
    assert by_day["2026-03-29"] == {"P": pytest.approx(1.0)}
    by_day = dict(compute_last_n_days_hours_by_project(conn, "dst", n=1, end_date=AUTUMN))
    assert by_day["2026-10-25"] == {"P": pytest.approx(3.0)}


def test_full_day_totals_on_dst_days(berlin_tz, conn):
    """Eine Session über den ganzen Tag zählt 23 h bzw. 25 h — die Woche
    (Mo–So, ISO-KW) verteilt Mitternachts-Sessions korrekt auf die Tage."""
    _session(conn, datetime(2026, 3, 28, 22, 0), datetime(2026, 3, 30, 2, 0))
    _session(conn, datetime(2026, 10, 25, 0, 0), datetime(2026, 10, 26, 0, 0))

    week = dict(compute_last_n_days_hours_by_project(conn, "dst", n=7, end_date=SPRING))
    assert list(week) == [f"2026-03-{d}" for d in range(23, 30)]
    assert week["2026-03-28"]["P"] == pytest.approx(2.0)
    assert week["2026-03-29"]["P"] == pytest.approx(23.0)
    nxt = dict(compute_last_n_days_hours_by_project(conn, "dst", n=1, end_date=date(2026, 3, 30)))
    assert nxt["2026-03-30"]["P"] == pytest.approx(2.0)

    autumn = dict(compute_last_n_days_hours_by_project(conn, "dst", n=7, end_date=AUTUMN))
    assert autumn["2026-10-25"]["P"] == pytest.approx(25.0)
    # Wochenfenster bleibt an Wanduhr-Mitternacht verankert (keine +86400-Drift).
    assert _timestamp_window(date(2026, 3, 23), SPRING) == ("2026-03-20 00:00:00", "2026-04-02 00:00:00")
    assert _timestamp_window(date(2026, 10, 19), AUTUMN) == ("2026-10-16 00:00:00", "2026-10-29 00:00:00")


def test_stats_daily_hours_on_dst_days(berlin_tz):
    rows = [
        ("start", datetime(2026, 3, 29, 1, 30)),
        ("stop", datetime(2026, 3, 29, 3, 30)),
        ("start", datetime(2026, 10, 25, 1, 30)),
        ("stop", datetime(2026, 10, 25, 3, 30)),
    ]
    df = pl.DataFrame(
        [
            {"user": "u", "project": "P", "event_type": et, "timestamp": ts, "date": ts.strftime("%d-%m-%Y")}
            for et, ts in rows
        ]
    )
    out = {r["date"]: r["hours"] for r in calculate_daily_project_hours(df).iter_rows(named=True)}
    assert out["2026-03-29"] == pytest.approx(1.0)
    assert out["2026-10-25"] == pytest.approx(3.0)


def test_arbzg_hints_use_real_time_on_dst_day(berlin_tz):
    """01:00–11:00 Wanduhr am 25.10. sind real 11 h → „über 10 h"."""
    d = datetime(2026, 10, 25)
    assert any("über 10 h" in h for h in arbzg_hints([(d.replace(hour=1), d.replace(hour=11))]))
    d = datetime(2026, 3, 29)  # 01:00–11:00 sind hier nur 9 h
    assert not any("über 10 h" in h for h in arbzg_hints([(d.replace(hour=1), d.replace(hour=11))]))


def test_day_list_shows_real_duration_on_dst_day(berlin_tz):
    """Tagesliste: 01:30–03:30 am 25.10.2026 zeigt 3:00 h."""
    from tkinter import END, Tk

    from app import App

    root = Tk()
    try:
        app = App(root)
        _session(app.db_conn, datetime(2026, 10, 25, 1, 30), datetime(2026, 10, 25, 3, 30), project="1")
        app.name_entry.set("dst")
        app.date_entry.delete(0, END)
        app.date_entry.insert(0, "25-10-2026")
        app.update_db_content()
        text = app.day_list.get("1.0", "end-1c")
        assert "01:30–03:30" in text and "3:00 h" in text
    finally:
        root.destroy()
