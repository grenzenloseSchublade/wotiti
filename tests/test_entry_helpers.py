"""Tests für tolerante Zeit-/Datumseingabe, Projekt-Umbenennung und Undo-Helfer."""

import os
import sys
from datetime import date, datetime

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

from db_helper import (
    create_connection,
    create_main_table,
    delete_session,
    fetch_events_by_ids,
    find_overlapping_sessions,
    get_daily_meta,
    get_last_stop_on_day,
    get_latest_open_start,
    get_recent_notes,
    log_event,
    rename_project,
    restore_events,
    set_daily_note,
    set_daily_transferred,
)
from utils import parse_clock, parse_duration_minutes, parse_time_range, parse_ui_date

# --- Parser -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("9", (9, 0)),
        ("09", (9, 0)),
        ("930", (9, 30)),
        ("0930", (9, 30)),
        ("9:30", (9, 30)),
        ("9.30", (9, 30)),
        ("9,30", (9, 30)),
        ("9.3", (9, 30)),
        ("9h30", (9, 30)),
        ("17 Uhr", (17, 0)),
        ("23:59", (23, 59)),
        ("0", (0, 0)),
    ],
)
def test_parse_clock_accepts(raw, expected):
    assert parse_clock(raw) == expected


@pytest.mark.parametrize("raw", ["", "24", "25:00", "9:60", "abc", "12345"])
def test_parse_clock_rejects(raw):
    assert parse_clock(raw) is None


@pytest.mark.parametrize(
    ("raw", "minutes"),
    [
        ("1h30", 90),
        ("1h 30m", 90),
        ("1h", 60),
        ("90m", 90),
        ("90 min", 90),
        ("1,5h", 90),
        ("1.5h", 90),
        ("+1:30", 90),
        ("+90", 90),
        ("+1,5", 90),
    ],
)
def test_parse_duration_accepts(raw, minutes):
    assert parse_duration_minutes(raw) == minutes


@pytest.mark.parametrize("raw", ["", "130", "12:30", "0h", "25h", "abc"])
def test_parse_duration_rejects_ambiguous_or_invalid(raw):
    # Nackte Zahlen / Uhrzeiten sind KEINE Dauer (sonst wäre „130" mehrdeutig).
    assert parse_duration_minutes(raw) is None


def test_parse_time_range():
    assert parse_time_range("9-12:30") == ((9, 0), (12, 30))
    assert parse_time_range("9 – 12.30") == ((9, 0), (12, 30))
    assert parse_time_range("8 bis 16") == ((8, 0), (16, 0))
    assert parse_time_range("9:30") is None
    assert parse_time_range("9-x") is None


def test_parse_ui_date():
    today = date(2026, 12, 8)
    assert parse_ui_date("26-05-2026", today) == date(2026, 5, 26)
    assert parse_ui_date("26.05.2026", today) == date(2026, 5, 26)
    assert parse_ui_date("26.5.26", today) == date(2026, 5, 26)
    assert parse_ui_date("26.5.", today) == date(2026, 5, 26)
    assert parse_ui_date("26.5", today) == date(2026, 5, 26)
    assert parse_ui_date("2026-05-26", today) == date(2026, 5, 26)
    assert parse_ui_date("31.02.2026", today) is None
    assert parse_ui_date("heute", today) is None
    # Ohne Jahr nie in der Zukunft: „28.12." im Januar = Vorjahr.
    assert parse_ui_date("28.12.", date(2027, 1, 5)) == date(2026, 12, 28)


# --- DB-Helfer ----------------------------------------------------------------


@pytest.fixture
def conn(tmp_path):
    c = create_connection(str(tmp_path / "t.db"))
    create_main_table(c)
    yield c
    c.close()


def _session(conn, project, start, stop, user="u"):
    log_event(conn, project, user, "start", timestamp=start)
    log_event(conn, project, user, "stop", timestamp=stop)


def _projects(conn):
    return sorted(r[0] for r in conn.execute("SELECT name FROM projects"))


def test_rename_project_moves_events_and_notes(conn):
    _session(conn, "Alt", datetime(2026, 5, 4, 9), datetime(2026, 5, 4, 10))
    set_daily_note(conn, "u", "Alt", "2026-05-04", "Notiz")
    ok, result = rename_project(conn, "Alt", "Neu")
    assert ok and result == "renamed"
    assert "Alt" not in _projects(conn) and "Neu" in _projects(conn)
    assert conn.execute("SELECT COUNT(*) FROM events WHERE project='Neu'").fetchone()[0] == 2
    assert get_daily_meta(conn, "u", "Neu", "2026-05-04")["note"] == "Notiz"


def test_rename_project_merges_into_existing(conn):
    _session(conn, "Kundensuport", datetime(2026, 5, 4, 9), datetime(2026, 5, 4, 10))
    _session(conn, "Kundensupport", datetime(2026, 5, 4, 11), datetime(2026, 5, 4, 12))
    set_daily_note(conn, "u", "Kundensuport", "2026-05-04", "Tickets")
    set_daily_note(conn, "u", "Kundensupport", "2026-05-04", "Telefon")
    set_daily_transferred(conn, "u", "Kundensupport", "2026-05-04", True, "2026-05-05")
    ok, result = rename_project(conn, "Kundensuport", "Kundensupport")
    assert ok and result == "merged"
    assert "Kundensuport" not in _projects(conn)
    meta = get_daily_meta(conn, "u", "Kundensupport", "2026-05-04")
    assert meta["note"] == "Telefon\nTickets"
    # Nur eine Seite war übertragen → zusammengeführt gilt als NICHT übertragen.
    assert meta["transferred"] is False
    assert conn.execute("SELECT COUNT(*) FROM events WHERE project='Kundensupport'").fetchone()[0] == 4


def test_rename_unknown_project_fails(conn):
    ok, _msg = rename_project(conn, "gibtsnicht", "x")
    assert not ok


def test_delete_and_restore_events_roundtrip(conn):
    _session(conn, "P", datetime(2026, 5, 4, 9), datetime(2026, 5, 4, 10))
    ids = [r[0] for r in conn.execute("SELECT id FROM events ORDER BY id")]
    backup = fetch_events_by_ids(conn, ids)
    assert delete_session(conn, ids[0], ids[1])
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    assert restore_events(conn, backup)
    assert sorted(r[0] for r in conn.execute("SELECT id FROM events")) == ids


def test_recent_notes_distinct_newest_first(conn):
    for day, note in (("2026-05-04", "A"), ("2026-05-05", "B"), ("2026-05-06", "A"), ("2026-05-07", "")):
        _session(conn, "P", datetime.fromisoformat(day + " 09:00"), datetime.fromisoformat(day + " 10:00"))
        set_daily_note(conn, "u", "P", day, note)
    assert get_recent_notes(conn, "u", "P") == ["A", "B"]
    assert get_recent_notes(conn, "u", "P", exclude_date="2026-05-06") == ["B", "A"]


def test_latest_open_start_and_last_stop(conn):
    _session(conn, "P", datetime(2026, 5, 4, 9), datetime(2026, 5, 4, 10))
    assert get_latest_open_start(conn, "u", "P") is None
    log_event(conn, "P", "u", "start", timestamp=datetime(2026, 5, 4, 11))
    _eid, ts = get_latest_open_start(conn, "u", "P")
    assert ts == datetime(2026, 5, 4, 11)
    assert get_last_stop_on_day(conn, "u", date(2026, 5, 4)) == datetime(2026, 5, 4, 10)
    assert get_last_stop_on_day(conn, "u", date(2026, 5, 5)) is None


def test_find_overlapping_sessions():
    s1 = {"start_id": 1, "stop_id": 2, "start_ts": datetime(2026, 5, 4, 9), "stop_ts": datetime(2026, 5, 4, 10)}
    s2 = {"start_id": 3, "stop_id": None, "start_ts": datetime(2026, 5, 4, 14), "stop_ts": None}
    hits = find_overlapping_sessions([s1, s2], datetime(2026, 5, 4, 9, 30), datetime(2026, 5, 4, 11))
    assert hits == [s1]
    # Angrenzend ist keine Überschneidung.
    assert find_overlapping_sessions([s1], datetime(2026, 5, 4, 10), datetime(2026, 5, 4, 11)) == []
    # Offene Session reicht unbegrenzt in die Zukunft.
    assert find_overlapping_sessions([s2], datetime(2026, 5, 4, 15), datetime(2026, 5, 4, 16)) == [s2]
    # Eigene IDs werden ignoriert.
    assert find_overlapping_sessions([s1], datetime(2026, 5, 4, 9), datetime(2026, 5, 4, 10), {1}) == []
