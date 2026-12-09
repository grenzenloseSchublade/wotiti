"""Tests für db_helper: Schema/CRUD, Session-Paarung, Dauerberechnung,
Stale-Session-/Heartbeat-Recovery, Pausen, Archivierung, Migrationen, Backups."""

import os
import platform
import sqlite3
import sys
from datetime import date, datetime, timedelta

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))
import db_helper
from db_helper import (
    TIMESTAMP_FORMAT,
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
    create_main_table,
    delete_event,
    delete_session,
    fetch_day_events,
    get_all_projects,
    get_all_users,
    get_archivable_overview,
    get_daily_meta,
    get_event_by_id,
    get_open_break,
    log_break_start,
    log_break_stop,
    log_start,
    log_stop,
    migrate_legacy_user_tables,
    migrate_repair_dates,
    pair_sessions_lifo,
    read_heartbeat,
    set_archived,
    set_daily_note,
    set_daily_transferred,
    set_daily_transferred_bulk,
    update_event,
    validate_event_pair,
    write_heartbeat,
)


@pytest.fixture
def db_conn(tmp_path):
    conn = create_connection(str(tmp_path / "test.db"))
    create_main_table(conn)
    yield conn
    conn.close()


def _session(conn, start, stop, project="P", name="u1"):
    log_start(project=project, name=name, timestamp=start, conn=conn)
    log_stop(project=project, name=name, timestamp=stop, conn=conn)


def _daily(conn, day, project="P", name="u1"):
    return calculate_daily_duration(project=project, name=name, date=day, conn=conn)


def _week(conn, n, end, name="u1"):
    return dict(compute_last_n_days_hours_by_project(conn, name, n=n, end_date=end))


def _stop_timestamps(conn):
    return [r[0] for r in conn.execute("SELECT timestamp FROM events WHERE event_type = 'stop' ORDER BY id")]


# ---------------------------------------------------------------------------
# Schema, Benutzer/Projekte, Event-CRUD
# ---------------------------------------------------------------------------


def test_create_main_table_creates_schema(db_conn):
    tables = {r[0] for r in db_conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"users", "events", "projects", "break_events", "daily_notes", "app_state"} <= tables


def test_users_and_projects_are_idempotent_and_auto_created(db_conn):
    """check_user/check_project liefern stabile IDs; log_start legt unbekannte
    Benutzer und Projekte an und leitet ``date`` immer aus dem Zeitstempel ab."""
    assert get_all_users(db_conn) == []
    assert check_user(db_conn, "alice") == check_user(db_conn, "alice")
    assert check_project(db_conn, "alpha") == check_project(db_conn, "alpha")

    # Abweichendes ``date`` wird verworfen (kein Tages-Drift).
    assert log_start(project="auto", name="bob", timestamp=datetime(2025, 4, 30, 12), date="29-04-2025", conn=db_conn)
    assert get_all_users(db_conn) == ["alice", "bob"]
    assert {"alpha", "auto"} <= set(get_all_projects(db_conn))
    row = db_conn.execute("SELECT timestamp, date FROM events").fetchone()
    assert row == ("2025-04-30 12:00:00", "30-04-2025")


def test_calculate_duration_total_across_days(db_conn):
    """Gesamtdauer über alle Tage: LIFO-Paarung + Union, Waise zählt nicht."""
    _session(db_conn, datetime(2025, 6, 2, 9), datetime(2025, 6, 2, 11))
    _session(db_conn, datetime(2025, 6, 3, 9), datetime(2025, 6, 3, 10))
    log_start(project="P", name="u1", timestamp=datetime(2025, 6, 4, 9), conn=db_conn)
    assert calculate_duration(project="P", name="u1", conn=db_conn) == 3 * 3600
    assert calculate_duration(project="P", name="nobody", conn=db_conn) == 0


def test_event_get_update_delete_roundtrip(db_conn):
    log_start(project="old", name="u1", timestamp=datetime(2025, 4, 29, 10), conn=db_conn)
    event_id = db_conn.execute("SELECT id FROM events").fetchone()[0]
    ev = get_event_by_id(db_conn, event_id)
    assert (ev["project"], ev["event_type"], ev["user"]) == ("old", "start", "u1")

    # Abweichendes ``date`` wird ignoriert und aus dem Zeitstempel abgeleitet.
    assert update_event(db_conn, event_id, "new", "2025-04-30 14:00:00", "29-04-2025") is True
    ev = get_event_by_id(db_conn, event_id)
    assert (ev["project"], ev["timestamp"], ev["date"]) == ("new", "2025-04-30 14:00:00", "30-04-2025")
    assert update_event(db_conn, event_id, "new", "NOT-A-TIMESTAMP", "30-04-2025") is False

    assert delete_event(db_conn, event_id) is True
    assert get_event_by_id(db_conn, event_id) is None
    assert delete_event(db_conn, event_id) is False


def test_delete_session(db_conn):
    """Löscht Start+Stop in einem Rutsch; offene Session (stop_id None) nur den Start."""
    _session(db_conn, datetime(2025, 1, 1, 9), datetime(2025, 1, 1, 10))
    log_start(project="P", name="u1", timestamp=datetime(2025, 1, 1, 11), conn=db_conn)
    ids = [r[0] for r in db_conn.execute("SELECT id FROM events ORDER BY id")]

    assert delete_session(db_conn, ids[0], ids[1]) is True
    assert delete_session(db_conn, ids[2], None) is True
    assert db_conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    assert delete_session(db_conn, None, None) is False


def test_validate_event_pair_detects_negative_duration(db_conn):
    _session(db_conn, datetime(2025, 4, 30, 14), datetime(2025, 4, 30, 13))
    stop_id = db_conn.execute("SELECT id FROM events WHERE event_type = 'stop'").fetchone()[0]
    ok, msg = validate_event_pair(db_conn, stop_id)
    assert ok is False
    assert "vor" in msg.lower() or "before" in msg.lower()


def test_fetch_day_events_window_filter_order_limit(db_conn):
    """fetch_day_events: Fenster [lo, hi), optionale Filter, Chronologie, Limit."""
    day = datetime(2023, 10, 2, 9, 0, 0)
    log_start(project="A", name="anna", timestamp=day, conn=db_conn)
    log_stop(project="A", name="anna", timestamp=day.replace(hour=10), conn=db_conn)
    log_start(project="B", name="bernd", timestamp=day.replace(hour=11), conn=db_conn)
    # Außerhalb des Fensters — darf nie auftauchen.
    log_start(project="A", name="anna", timestamp=datetime(2023, 10, 9, 9, 0, 0), conn=db_conn)

    lo, hi = "2023-10-02 00:00:00", "2023-10-03 00:00:00"
    rows = fetch_day_events(db_conn, lo, hi)
    # Zeilenformat (id, user, project, event_type, timestamp), chronologisch.
    assert [(r[1], r[2], r[3]) for r in rows] == [
        ("anna", "A", "start"),
        ("anna", "A", "stop"),
        ("bernd", "B", "start"),
    ]
    assert [r[4] for r in rows] == sorted(r[4] for r in rows)

    assert fetch_day_events(db_conn, lo, hi, user="anna") == [r for r in rows if r[1] == "anna"]
    assert fetch_day_events(db_conn, lo, hi, user="anna", project="A") == [
        r for r in rows if r[1] == "anna" and r[2] == "A"
    ]
    assert fetch_day_events(db_conn, lo, hi, limit=2) == rows[:2]
    assert fetch_day_events(None, lo, hi) == []


# ---------------------------------------------------------------------------
# LIFO-Paarung und Stop-Clamp
# ---------------------------------------------------------------------------


def test_pair_sessions_lifo_overlap():
    """LIFO: jüngster offener Start bindet den Stop (nested 09-12, 10-11)."""
    evs = [
        ("start", datetime(2026, 6, 23, 9, 0)),
        ("start", datetime(2026, 6, 23, 10, 0)),
        ("stop", datetime(2026, 6, 23, 11, 0)),
        ("stop", datetime(2026, 6, 23, 12, 0)),
    ]
    assert set(pair_sessions_lifo(evs)) == {
        (datetime(2026, 6, 23, 10, 0), datetime(2026, 6, 23, 11, 0)),
        (datetime(2026, 6, 23, 9, 0), datetime(2026, 6, 23, 12, 0)),
    }


def test_pair_sessions_lifo_back_to_back_no_zero_pair():
    """Stop A == Start B (Rücken-an-Rücken) → zwei normale Sessions.

    Regression: Der frühere Tiebreak (Start vor Stop bei Gleichstand) ließ den
    Stop um 12:00 den GLEICHZEITIGEN Start binden → 0h-Paar plus Mega-Session
    09-13 — im Widerspruch zur FIFO-Tagesliste.
    """
    evs = [
        ("start", datetime(2026, 6, 23, 9, 0)),
        ("stop", datetime(2026, 6, 23, 12, 0)),
        ("start", datetime(2026, 6, 23, 12, 0)),
        ("stop", datetime(2026, 6, 23, 13, 0)),
    ]
    assert sorted(pair_sessions_lifo(evs)) == [
        (datetime(2026, 6, 23, 9, 0), datetime(2026, 6, 23, 12, 0)),
        (datetime(2026, 6, 23, 12, 0), datetime(2026, 6, 23, 13, 0)),
    ]


def test_pair_sessions_lifo_lone_equal_ts_pair_stays_zero_duration():
    """Einzelnes Start/Stop-Paar mit identischem Zeitstempel bleibt 0h-Paar.

    Ohne älteren offenen Start bindet der Stop den gleichzeitigen Start —
    keine zwei Waisen (verwaister Stop + ewig „offener" Start).
    """
    ts = datetime(2026, 6, 23, 12, 0)
    for evs in ([("start", ts), ("stop", ts)], [("stop", ts), ("start", ts)]):
        assert list(pair_sessions_lifo(evs)) == [(ts, ts)]


def test_log_stop_dst_fold_clamped_to_start(db_conn, monkeypatch):
    """Zeitumstellung (Uhr zurück): LIVE-Stop (now()-Pfad) naiv VOR dem
    offenen Start → geclampt.

    Ohne Clamp würde der Stop beim Paaren zur Waise und die Session bliebe
    scheinbar offen (Zeit via close_stale_sessions endgültig weg). Der Clamp
    greift NUR ohne expliziten Zeitstempel — daher wird hier now() gepatcht.
    """
    log_start(project="p", name="dst_user", timestamp=datetime(2026, 10, 25, 2, 45), conn=db_conn)

    class _FoldNow(datetime):
        """now() liefert die bereits zurückgestellte Uhr (02:15 im Fold)."""

        @classmethod
        def now(cls, tz=None):
            return cls(2026, 10, 25, 2, 15)

    monkeypatch.setattr(db_helper, "datetime", _FoldNow)
    assert log_stop(project="p", name="dst_user", conn=db_conn) is True  # Live-Stop: kein Timestamp

    rows = db_conn.execute("SELECT event_type, timestamp FROM events ORDER BY id").fetchall()
    assert rows == [("start", "2026-10-25 02:45:00"), ("stop", "2026-10-25 02:45:00")]


def test_log_stop_explicit_backdated_within_hour_not_clamped(db_conn):
    """Editor-Nachtrag: expliziter Stop < 1 h VOR dem offenen Start bleibt exakt.

    13:30 zu einem offenen Start 14:00 gehört oft zu einem GANZ ANDEREN,
    vergessenen Start — er darf nie still auf 14:00 hochgeclampt werden
    (Regression: FIFO paarte sonst Phantom-Arbeitszeit ins Firmensystem).
    """
    log_start(project="p", name="edit_user", timestamp=datetime(2026, 6, 23, 14, 0), conn=db_conn)
    assert log_stop(project="p", name="edit_user", timestamp=datetime(2026, 6, 23, 13, 30), conn=db_conn) is True
    assert _stop_timestamps(db_conn) == ["2026-06-23 13:30:00"]


# ---------------------------------------------------------------------------
# Tagesdauer: Union, Waisen, Mitternacht, Timestamp-Fenster
# ---------------------------------------------------------------------------


def test_daily_duration_union_on_overlap(db_conn):
    """Überschneidende Sessions zählen als Vereinigung, nicht doppelt.

    09-11 + 10-12 überlappen → 09-12 = 3 h; dazu disjunkt 13-14 = 1 h.
    """
    log_start(project="P", name="u1", timestamp=datetime(2026, 6, 23, 9, 0), conn=db_conn)
    log_start(project="P", name="u1", timestamp=datetime(2026, 6, 23, 10, 0), conn=db_conn)
    log_stop(project="P", name="u1", timestamp=datetime(2026, 6, 23, 11, 0), conn=db_conn)
    log_stop(project="P", name="u1", timestamp=datetime(2026, 6, 23, 12, 0), conn=db_conn)
    _session(db_conn, datetime(2026, 6, 23, 13), datetime(2026, 6, 23, 14))
    assert _daily(db_conn, "23-06-2026") == 4 * 3600


def test_daily_duration_orphan_no_inflation(db_conn):
    """Regression >22h: ein verwaister Start darf keine Folgetage aufblähen.

    Vergessener Start am 20.06 (kein Stopp) + zwei normale 8h-Tage → 0/8/8h,
    nicht 15/32/17h (FIFO-Cross-Day-Mega-Paar).
    """
    log_start(project="P", name="u1", timestamp=datetime(2026, 6, 20, 9, 0), conn=db_conn)  # Waise
    _session(db_conn, datetime(2026, 6, 21, 9), datetime(2026, 6, 21, 17))
    _session(db_conn, datetime(2026, 6, 22, 9), datetime(2026, 6, 22, 17))
    assert _daily(db_conn, "20-06-2026") == 0
    assert _daily(db_conn, "21-06-2026") == 8 * 3600
    assert _daily(db_conn, "22-06-2026") == 8 * 3600


def test_calculate_daily_duration_splits_midnight(db_conn):
    """Session 23:50 → 00:30: 10 min am Tag A, 30 min am Tag B."""
    _session(db_conn, datetime(2025, 4, 30, 23, 50), datetime(2025, 5, 1, 0, 30))
    assert _daily(db_conn, "30-04-2025") == 600
    assert _daily(db_conn, "01-05-2025") == 1800


def test_daily_duration_ignores_far_history(db_conn):
    """calculate_daily_duration nutzt das Timestamp-Fenster (±1 Tag) statt der Voll-Historie."""
    _session(db_conn, datetime(2025, 1, 15, 9), datetime(2025, 1, 15, 17))
    _session(db_conn, datetime(2025, 6, 2, 10), datetime(2025, 6, 2, 11, 30))
    assert _daily(db_conn, "02-06-2025") == 5400
    assert _daily(db_conn, "20-01-2025") == 0


def test_migrate_repair_dates_fixes_drift(db_conn):
    """Migration repariert events.date, das vom Zeitstempel abweicht (idempotent)."""
    check_user(db_conn, "u1")
    db_conn.execute(
        "INSERT INTO events (user_id, project, event_type, timestamp, date) "
        "VALUES (1, 'p', 'start', '2025-04-30 14:00:00', '29-04-2025')"
    )
    db_conn.execute(
        "INSERT INTO events (user_id, project, event_type, timestamp, date) "
        "VALUES (1, 'p', 'stop', '2025-04-30 15:00:00', '30-04-2025')"
    )
    db_conn.commit()
    assert migrate_repair_dates(db_conn) == 1
    rows = db_conn.execute("SELECT timestamp, date FROM events ORDER BY id").fetchall()
    assert rows == [("2025-04-30 14:00:00", "30-04-2025"), ("2025-04-30 15:00:00", "30-04-2025")]
    assert migrate_repair_dates(db_conn) == 0


# ---------------------------------------------------------------------------
# Wochen-/n-Tage-Aggregation je Projekt (Freeze-Fix: Timestamp-Fenster)
# ---------------------------------------------------------------------------


def test_compute_last_n_days_hours_by_project(db_conn):
    """Pro Tag ein {project: hours}-Dict; leere Tage und unbekannte Nutzer → {}."""
    _session(db_conn, datetime(2025, 6, 2, 9), datetime(2025, 6, 2, 11), project="A")
    _session(db_conn, datetime(2025, 6, 2, 13), datetime(2025, 6, 2, 14), project="B")

    days = _week(db_conn, 3, date(2025, 6, 3))
    assert list(days) == ["2025-06-01", "2025-06-02", "2025-06-03"]
    assert days["2025-06-02"] == {"A": pytest.approx(2.0), "B": pytest.approx(1.0)}
    assert days["2025-06-03"] == {}
    assert all(d == {} for d in _week(db_conn, 2, date(2025, 6, 3), name="nobody").values())


def test_week_hours_ignores_events_outside_window(db_conn):
    """Alte Events (außerhalb des ±1-Tage-Fensters) ändern die Wochensummen nicht."""
    _session(db_conn, datetime(2025, 5, 1, 9), datetime(2025, 5, 1, 17))
    _session(db_conn, datetime(2025, 6, 2, 9), datetime(2025, 6, 2, 11))
    days = _week(db_conn, 7, date(2025, 6, 3))
    assert days["2025-06-02"]["P"] == pytest.approx(2.0)
    assert sum(sum(d.values()) for d in days.values()) == pytest.approx(2.0)


@pytest.mark.parametrize(
    ("start", "stop", "day"),
    [
        # Start am Vortag des Fensters (2025-05-28 .. 06-03) → 1 h am ersten Tag.
        (datetime(2025, 5, 27, 23), datetime(2025, 5, 28, 1), "2025-05-28"),
        # Stop am Folgetag des Fensters → 1 h am letzten Tag.
        (datetime(2025, 6, 3, 23), datetime(2025, 6, 4, 1), "2025-06-03"),
    ],
    ids=["window_start", "window_end"],
)
def test_week_hours_midnight_session_at_window_edge(db_conn, start, stop, day):
    _session(db_conn, start, stop)
    days = _week(db_conn, 7, date(2025, 6, 3))
    assert days[day]["P"] == pytest.approx(1.0)
    assert sum(sum(d.values()) for d in days.values()) == pytest.approx(1.0)


def test_week_hours_session_spanning_two_midnights(db_conn):
    """Session Fr 22:00 → So 01:00 (2 Mitternächte, App lief durch) wird voll verbucht."""
    _session(db_conn, datetime(2025, 6, 6, 22), datetime(2025, 6, 8, 1))
    days = _week(db_conn, 7, date(2025, 6, 8))
    assert days["2025-06-06"]["P"] == pytest.approx(2.0)  # Fr: 22-24 Uhr
    assert days["2025-06-07"]["P"] == pytest.approx(24.0)  # Sa: kompletter Tag
    assert days["2025-06-08"]["P"] == pytest.approx(1.0)  # So: 0-1 Uhr
    # Auch am Fensterrand: Fenster endet AM Freitag → Fr braucht den So-Stop (+3-Tage-Rand).
    assert _daily(db_conn, "06-06-2025") == 7200


def test_week_hours_orphan_stop_outside_margin_dropped(db_conn):
    """Verwaister Stop im Fenster paart nicht mit Wochen-altem verwaisten Start.

    Bewusste Verhaltensänderung des Timestamp-Fensters: früher hätte die
    LIFO-Paarung über die Voll-Historie ein Phantom-Paar über Wochen gebildet
    (bis zu 24 h pro Zwischentag); jetzt wird der Stop ohne Start verworfen.
    """
    user_id = check_user(db_conn, "u1")
    log_start(project="P", name="u1", timestamp=datetime(2025, 5, 10, 9, 0), conn=db_conn)
    # Verwaister Stop mitten im Fenster (direkt eingefügt, um close_stale zu umgehen).
    stop_ts = datetime(2025, 6, 2, 12, 0)
    db_conn.execute(
        "INSERT INTO events (user_id, project, event_type, timestamp, date) VALUES (?, 'P', 'stop', ?, ?)",
        (user_id, stop_ts.strftime(TIMESTAMP_FORMAT), stop_ts.strftime("%d-%m-%Y")),
    )
    db_conn.commit()
    days = _week(db_conn, 7, date(2025, 6, 3))
    assert sum(sum(d.values()) for d in days.values()) == 0.0


def test_timezone_aware_timestamp_row_is_skipped(db_conn):
    """Eine tz-behaftete Timestamp-Zeile (hand-editierte DB) crasht die Paarung nicht."""
    user_id = check_user(db_conn, "u1")
    _session(db_conn, datetime(2025, 6, 2, 9), datetime(2025, 6, 2, 10))
    db_conn.execute(
        "INSERT INTO events (user_id, project, event_type, timestamp, date) "
        "VALUES (?, 'P', 'start', '2025-06-02 11:00:00+02:00', '02-06-2025')",
        (user_id,),
    )
    db_conn.commit()
    assert _daily(db_conn, "02-06-2025") == 3600
    assert _week(db_conn, 3, date(2025, 6, 3))["2025-06-02"]["P"] == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# Stale-Sessions und Heartbeat (Absturz-Recovery)
# ---------------------------------------------------------------------------


def test_close_stale_sessions_back_to_back_closes_younger_start(db_conn):
    """Rücken-an-Rücken + Absturz: Der JÜNGERE Start ist der offene.

    start 09, stop 12, start 12 (App stirbt) → der Stop um 12:00 gehört zur
    09-12-Session; close_stale_sessions muss den 12:00-Start schließen (Stop
    bei 12:00), nicht den 09:00-Start — sonst wären die 3 h verloren.
    """
    _session(db_conn, datetime(2026, 6, 23, 9), datetime(2026, 6, 23, 12))
    log_start(project="P", name="u1", timestamp=datetime(2026, 6, 23, 12, 0), conn=db_conn)

    assert close_stale_sessions(db_conn) == 1
    assert _stop_timestamps(db_conn) == ["2026-06-23 12:00:00", "2026-06-23 12:00:00"]
    assert _daily(db_conn, "23-06-2026") == 3 * 3600


def test_close_stale_sessions_interleaved_double_open(db_conn):
    """close_stale schließt auch einen verschachtelten Doppel-Start (start,start,stop).

    Der frühere NOT-EXISTS-Detektor übersah das (beide Starts haben einen
    späteren Stopp). LIFO erkennt den unpaarigen Start und schließt ihn.
    """
    log_start(project="P", name="u1", timestamp=datetime(2026, 6, 23, 9, 0), conn=db_conn)
    _session(db_conn, datetime(2026, 6, 23, 10), datetime(2026, 6, 23, 11))

    assert close_stale_sessions(db_conn) == 1
    assert close_stale_sessions(db_conn) == 0  # idempotent
    # Waise mit Null-Dauer geschlossen → nur die reale 1 h (10-11) zählt.
    assert _daily(db_conn, "23-06-2026") == 3600


def test_write_read_clear_heartbeat(db_conn):
    """write_heartbeat persistiert genau einen last_seen; Überschreiben und Löschen."""
    assert read_heartbeat(db_conn) is None
    assert write_heartbeat(db_conn, datetime(2026, 6, 23, 10, 0)) is True
    assert write_heartbeat(db_conn, datetime(2026, 6, 23, 10, 1)) is True
    assert read_heartbeat(db_conn) == datetime(2026, 6, 23, 10, 1)
    assert db_conn.execute("SELECT COUNT(*) FROM app_state WHERE key = 'last_seen'").fetchone()[0] == 1
    assert clear_heartbeat(db_conn) is True
    assert read_heartbeat(db_conn) is None


def test_close_stale_sessions_uses_heartbeat(db_conn):
    """Verwaister Start endet auf dem letzten Heartbeat statt mit Null-Dauer."""
    log_start(project="P", name="u1", timestamp=datetime(2026, 6, 23, 10, 0), conn=db_conn)
    write_heartbeat(db_conn, datetime(2026, 6, 23, 12, 0))

    assert close_stale_sessions(db_conn) == 1
    row = db_conn.execute("SELECT timestamp, date FROM events WHERE event_type = 'stop'").fetchone()
    assert row == ("2026-06-23 12:00:00", "23-06-2026")
    assert _daily(db_conn, "23-06-2026") == 7200
    # Heartbeat ist verbraucht — ein zweiter Lauf schließt nichts erneut.
    assert read_heartbeat(db_conn) is None
    assert close_stale_sessions(db_conn) == 0


def test_close_stale_sessions_heartbeat_before_start(db_conn):
    """Heartbeat VOR dem verwaisten Start: Fallback auf Null-Dauer am Start."""
    log_start(project="P", name="u1", timestamp=datetime(2026, 6, 23, 10, 0), conn=db_conn)
    write_heartbeat(db_conn, datetime(2026, 6, 23, 9, 0))

    assert close_stale_sessions(db_conn) == 1
    assert _stop_timestamps(db_conn) == ["2026-06-23 10:00:00"]
    assert _daily(db_conn, "23-06-2026") == 0


def test_stale_sessions_and_heartbeat_on_legacy_db_without_app_state(db_conn):
    """Alt-DB ohne app_state-Tabelle läuft unverändert (Guards, Null-Dauer)."""
    db_conn.execute("DROP TABLE app_state")
    db_conn.commit()

    assert read_heartbeat(db_conn) is None
    assert write_heartbeat(db_conn, datetime(2026, 6, 23, 12, 0)) is False

    log_start(project="P", name="u1", timestamp=datetime(2026, 6, 23, 10, 0), conn=db_conn)
    assert close_stale_sessions(db_conn) == 1
    assert _stop_timestamps(db_conn) == ["2026-06-23 10:00:00"]
    assert close_stale_sessions(db_conn) == 0


# ---------------------------------------------------------------------------
# Pausen (break_events): Lebenszyklus und Crash-Recovery
# ---------------------------------------------------------------------------


def test_break_roundtrip_daily_sum_and_no_duplicate_open(db_conn):
    """log_break_start → offene Pause; zweiter Start legt KEINE zweite Zeile an;
    log_break_stop schließt mit korrekter Dauer, Tagessumme nur am richtigen Tag."""
    assert get_open_break("P", "u1", conn=db_conn) is None
    started = datetime(2026, 6, 23, 12, 0)
    assert log_break_start(
        project="P", name="u1", break_kind="short", source="pomodoro_break", started_at=started, conn=db_conn
    )
    assert log_break_start(
        project="P", name="u1", break_kind="manual", started_at=started + timedelta(minutes=1), conn=db_conn
    )
    assert db_conn.execute("SELECT COUNT(*) FROM break_events WHERE ended_at IS NULL").fetchone()[0] == 1

    ob = get_open_break("P", "u1", conn=db_conn)
    assert (ob["break_kind"], ob["started_at"], ob["is_auto"], ob["source"]) == (
        "short",
        "2026-06-23 12:00:00",
        True,
        "pomodoro_break",
    )

    assert log_break_stop(project="P", name="u1", ended_at=started + timedelta(minutes=10), conn=db_conn) is True
    assert get_open_break("P", "u1", conn=db_conn) is None
    row = db_conn.execute("SELECT ended_at, duration_seconds FROM break_events WHERE id = ?", (ob["id"],)).fetchone()
    assert row == ("2026-06-23 12:10:00", 600)
    assert calculate_daily_break_duration(name="u1", date="23-06-2026", conn=db_conn) == 600
    assert calculate_daily_break_duration(name="u1", date="24-06-2026", conn=db_conn) == 0


def test_close_stale_breaks_after_crash(db_conn):
    """Crash während einer Pause: der nächste Start schließt die verwaiste
    Pause mit ended_at = started_at und Dauer 0 (Spiegel von
    close_stale_sessions) — die Wanduhr-Zeit über den Crash hinweg ist keine
    Pause. Geschlossene Pausen bleiben unangetastet; zweiter Lauf idempotent."""
    assert close_stale_breaks(None) == 0
    assert close_stale_breaks(db_conn) == 0
    done = datetime(2026, 6, 22, 10, 0)
    log_break_start(project="P", name="u1", break_kind="short", started_at=done, conn=db_conn)
    log_break_stop(project="P", name="u1", ended_at=done + timedelta(minutes=5), conn=db_conn)
    log_break_start(project="P", name="u1", break_kind="long", started_at=datetime(2026, 6, 22, 15), conn=db_conn)

    assert close_stale_breaks(db_conn) == 1
    assert get_open_break("P", "u1", conn=db_conn) is None
    rows = db_conn.execute("SELECT started_at, ended_at, duration_seconds FROM break_events ORDER BY id").fetchall()
    assert rows == [
        ("2026-06-22 10:00:00", "2026-06-22 10:05:00", 300),
        ("2026-06-22 15:00:00", "2026-06-22 15:00:00", 0),
    ]
    assert close_stale_breaks(db_conn) == 0


def test_log_break_stop_invalid_started_at_returns_false(db_conn):
    """Hand-editierter ``started_at`` → ValueError wird gefangen, kein Crash."""
    create_break_events_table(db_conn)
    user_id = check_user(db_conn, "brk_user")
    db_conn.execute(
        "INSERT INTO break_events (user_id, project, break_kind, started_at, is_auto, source)"
        " VALUES (?, 'p', 'manual', 'kaputt', 0, 'manual_break')",
        (user_id,),
    )
    db_conn.commit()
    assert log_break_stop(project="p", name="brk_user", conn=db_conn) is False


# ---------------------------------------------------------------------------
# Übertragen-Status (daily_notes.transferred)
# ---------------------------------------------------------------------------


def test_set_daily_transferred_keeps_original_transferred_at(db_conn):
    """Einzel- und Bulk-Writer überschreiben ein bestehendes transferred_at nie;
    Bulk zählt nur tatsächlich geänderte Zeilen und überspringt Leer-Einträge."""
    check_user(db_conn, "u1")
    set_daily_transferred(db_conn, "u1", "A", "2025-06-02", True, transferred_at="2025-06-01")
    set_daily_transferred(db_conn, "u1", "A", "2025-06-02", True, transferred_at="2025-06-09")
    assert get_daily_meta(db_conn, "u1", "A", "2025-06-02")["transferred_at"] == "2025-06-01"

    items = [("A", "2025-06-02"), ("B", "2025-06-02"), ("A", "2025-06-03")]
    assert set_daily_transferred_bulk(db_conn, "u1", items, True, transferred_at="2025-06-05") == 2
    assert get_daily_meta(db_conn, "u1", "A", "2025-06-02")["transferred_at"] == "2025-06-01"
    for project, day in items[1:]:
        meta = get_daily_meta(db_conn, "u1", project, day)
        assert (meta["transferred"], meta["transferred_at"]) == (True, "2025-06-05")

    assert set_daily_transferred_bulk(db_conn, "u1", [], True) == 0
    assert set_daily_transferred_bulk(None, "u1", items, True) == 0
    assert set_daily_transferred_bulk(db_conn, "u1", [("", "2025-06-02"), ("A", "")], True) == 0


def test_set_daily_transferred_bulk_clear_removes_empty_rows(db_conn):
    """Zurücksetzen entfernt Zeilen ohne Notiz (Aufräum-Semantik) und erhält Notizen."""
    check_user(db_conn, "u1")
    set_daily_note(db_conn, "u1", "A", "2025-06-02", "wichtige Notiz")
    items = [("A", "2025-06-02"), ("B", "2025-06-02")]
    set_daily_transferred_bulk(db_conn, "u1", items, True, transferred_at="2025-06-05")

    assert set_daily_transferred_bulk(db_conn, "u1", items, False) == 2
    meta_a = get_daily_meta(db_conn, "u1", "A", "2025-06-02")
    assert (meta_a["note"], meta_a["transferred"]) == ("wichtige Notiz", False)
    assert db_conn.execute("SELECT COUNT(*) FROM daily_notes WHERE project = 'B'").fetchone()[0] == 0


# ---------------------------------------------------------------------------
# Archivierung: Benutzer/Projekte ausblenden statt löschen
# ---------------------------------------------------------------------------


def test_archive_hides_user_and_project_but_keeps_data(db_conn):
    check_user(db_conn, "aktiv")
    _session(db_conn, datetime(2025, 6, 2, 9), datetime(2025, 6, 2, 10), project="Alt", name="alt")

    assert set_archived(db_conn, "user", "alt", True) is True
    assert set_archived(db_conn, "project", "Alt", True) is True
    assert get_all_users(db_conn) == ["aktiv"]
    assert get_all_users(db_conn, include_archived=True) == ["aktiv", "alt"]
    assert "Alt" not in get_all_projects(db_conn)
    assert "Alt" in get_all_projects(db_conn, include_archived=True)
    # Daten unangetastet; Übersicht liefert Name, Flag und Event-Anzahl.
    assert _daily(db_conn, "02-06-2025", project="Alt", name="alt") == 3600
    overview = get_archivable_overview(db_conn)
    assert ("alt", True, 2) in overview["users"]
    assert ("Alt", True, 2) in overview["projects"]

    assert set_archived(db_conn, "user", "alt", False) is True
    assert get_all_users(db_conn) == ["aktiv", "alt"]


def test_set_archived_rejects_bad_input(db_conn):
    check_user(db_conn, "u1")
    assert set_archived(db_conn, "group", "u1", True) is False
    assert set_archived(db_conn, "user", "", True) is False
    assert set_archived(None, "user", "u1", True) is False
    assert set_archived(db_conn, "user", "gibtsnicht", True) is False


# ---------------------------------------------------------------------------
# Verbindung (Pragmas) und Migration alter Datenbanken
# ---------------------------------------------------------------------------


def test_create_connection_pragmas_and_foreign_keys(tmp_path):
    """WAL, synchronous=NORMAL und foreign_keys=ON (Events mit unbekanntem user_id abgewiesen)."""
    conn = create_connection(str(tmp_path / "pragma.db"))
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1  # 1 = NORMAL
        create_main_table(conn)
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO events (user_id, project, event_type, timestamp, date)"
                " VALUES (99999, 'P', 'start', '2025-06-02 09:00:00', '02-06-2025')"
            )
    finally:
        conn.close()


def test_old_journal_db_opens_and_reads(tmp_path):
    """Alt-DB im klassischen Rollback-Journal öffnet, liest und rollt zurück.

    Simuliert eine vor der WAL-Umstellung angelegte Datenbank: Schema + Daten
    ohne Pragmas geschrieben (journal_mode=delete). create_connection muss sie
    öffnen, auf WAL heben und die Daten unverändert liefern; der dokumentierte
    Rollback (PRAGMA journal_mode=DELETE) muss das Dateiformat zurückstellen.
    """
    db_file = str(tmp_path / "alt.db")
    old = sqlite3.connect(db_file)  # bewusst OHNE create_connection
    old.execute("CREATE TABLE users (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL)")
    old.execute(
        "CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,"
        " project TEXT, event_type TEXT, timestamp DATETIME, date TEXT,"
        " FOREIGN KEY (user_id) REFERENCES users(id))"
    )
    old.execute("INSERT INTO users (name) VALUES ('alt_user')")
    old.execute(
        "INSERT INTO events (user_id, project, event_type, timestamp, date)"
        " VALUES (1, 'P', 'start', '2025-06-02 09:00:00', '02-06-2025')"
    )
    old.commit()
    assert old.execute("PRAGMA journal_mode").fetchone()[0].lower() == "delete"
    old.close()

    conn = create_connection(db_file)
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        rows = conn.execute("SELECT user_id, project, event_type FROM events").fetchall()
        assert rows == [(1, "P", "start")]
        # Dokumentierter Rollback: zurück aufs klassische Journal.
        assert conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0].lower() == "delete"
    finally:
        conn.close()


def _make_legacy_db(path, tables):
    """Synthetische Alt-Schema-DB (vor der zentralen events-Tabelle): nur
    ``<name>_events``-Tabellen. ``tables``: {tabelle: [(project, event_type, timestamp, date), ...]}."""
    old = sqlite3.connect(path)
    for table_name, rows in tables.items():
        old.execute(
            f'CREATE TABLE "{table_name}" ('
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " project TEXT NOT NULL,"
            " event_type TEXT,"
            " timestamp DATETIME NOT NULL,"
            " date TEXT NOT NULL)"
        )
        old.executemany(
            f'INSERT INTO "{table_name}" (project, event_type, timestamp, date) VALUES (?, ?, ?, ?)',
            rows,
        )
    old.commit()
    old.close()


def test_migrate_legacy_user_tables_full_and_idempotent(tmp_path):
    """Alt-Schema-DB (user_<name>-Tabellen): Migration vollständig, zweiter
    Lauf idempotent (Marker in migration_log) — der Beweis, dass alte DBs
    importierbar bleiben."""
    db_file = str(tmp_path / "legacy.db")
    hans_rows = [
        ("P1", "start", "2020-05-04 09:00:00", "04-05-2020"),
        ("P1", "stop", "2020-05-04 17:00:00", "04-05-2020"),
        ("P2", "start", "2020-05-05 08:30:00", "05-05-2020"),
    ]
    karla_rows = [("P1", "start", "2020-05-04 10:00:00", "04-05-2020")]
    _make_legacy_db(db_file, {"hans_events": hans_rows, "karla_events": karla_rows})

    conn = create_connection(db_file)
    try:
        assert create_main_table(conn) is True
        assert migrate_legacy_user_tables(conn) is True

        users = dict(conn.execute("SELECT name, id FROM users").fetchall())
        assert set(users) == {"hans", "karla"}
        migrated = conn.execute(
            "SELECT u.name, e.project, e.event_type, e.timestamp, e.date"
            " FROM events e JOIN users u ON u.id = e.user_id ORDER BY e.id"
        ).fetchall()
        assert migrated == [("hans", *r) for r in hans_rows] + [("karla", *r) for r in karla_rows]

        # Marker je Tabelle gesetzt; Legacy-Tabellen bleiben unangetastet.
        log_tables = {r[0] for r in conn.execute("SELECT table_name FROM migration_log").fetchall()}
        assert log_tables == {"hans_events", "karla_events"}
        assert conn.execute('SELECT COUNT(*) FROM "hans_events"').fetchone()[0] == len(hans_rows)

        # Zweiter Lauf (z. B. nächster App-Start): keine Duplikate.
        assert migrate_legacy_user_tables(conn) is True
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == len(hans_rows) + len(karla_rows)
        assert conn.execute("SELECT COUNT(*) FROM migration_log").fetchone()[0] == 2
    finally:
        conn.close()


def test_migrate_legacy_skips_non_legacy_schema(tmp_path):
    """Eine *_events-Tabelle ohne Legacy-Spalten wird defensiv übersprungen
    (kein Marker, keine Events) — die Migration läuft trotzdem durch."""
    assert migrate_legacy_user_tables(None) is False
    db_file = str(tmp_path / "kaputt.db")
    old = sqlite3.connect(db_file)
    old.execute('CREATE TABLE "kaputt_events" (id INTEGER PRIMARY KEY, payload TEXT)')
    old.execute("INSERT INTO \"kaputt_events\" (payload) VALUES ('x')")
    old.commit()
    old.close()

    conn = create_connection(db_file)
    try:
        create_main_table(conn)
        assert migrate_legacy_user_tables(conn) is True
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
        # Auch break_events (endet auf _events) gilt nie als Legacy.
        assert conn.execute("SELECT COUNT(*) FROM migration_log").fetchone()[0] == 0
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# backup_database_daily: tägliches Backup mit Rotation (sqlite3-Backup-API)
# ---------------------------------------------------------------------------


def _make_backup_source_db(path):
    """Frische DB mit einem Benutzer — als Quelle für Backup-Tests."""
    conn = create_connection(str(path))
    create_main_table(conn)
    check_user(conn, "backup_user")
    return conn


def _today():
    return datetime.now().strftime("%Y-%m-%d")


def test_backup_database_daily_once_per_day(tmp_path):
    """Erstes Backup des Tages: backups/<name>-YYYY-MM-DD.db, lesbare Kopie ohne
    .tmp-Rest; zweiter Aufruf am selben Tag schreibt nicht neu."""
    db_path = tmp_path / "meine.db"
    conn = _make_backup_source_db(db_path)
    try:
        first = backup_database_daily(conn, str(db_path))
        mtime = os.stat(first).st_mtime_ns
        check_user(conn, "spaeter_user")  # DB ändert sich NACH dem Backup
        second = backup_database_daily(conn, str(db_path))
    finally:
        conn.close()

    assert first == second == str(tmp_path / "backups" / f"meine-{_today()}.db")
    assert os.stat(first).st_mtime_ns == mtime
    assert list((tmp_path / "backups").iterdir()) == [tmp_path / "backups" / f"meine-{_today()}.db"]
    # Konsistente Kopie (Backup-API kopiert auch den WAL-Anteil), Stand des ersten Aufrufs.
    backup_conn = create_connection(first)
    try:
        assert get_all_users(backup_conn) == ["backup_user"]
    finally:
        backup_conn.close()


def test_backup_database_daily_rotation_keeps_last_seven(tmp_path):
    """Nur die jüngsten 7 Backups DIESER DB bleiben; fremde Stämme unberührt."""
    db_path = tmp_path / "app.db"
    conn = _make_backup_source_db(db_path)
    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    old_names = [f"app-2020-01-{d:02d}.db" for d in range(1, 10)]  # 9 alte Backups
    for n in old_names:
        (backup_dir / n).write_bytes(b"alt")
    (backup_dir / "andere-2020-01-01.db").write_bytes(b"fremd")  # anderer DB-Stamm

    try:
        assert backup_database_daily(conn, str(db_path)) is not None
    finally:
        conn.close()

    kept = sorted(p.name for p in backup_dir.glob("app-*.db"))
    assert kept == sorted([*old_names[3:], f"app-{_today()}.db"])  # die 3 ältesten sind weg
    assert (backup_dir / "andere-2020-01-01.db").exists()


def test_backup_database_daily_failures_return_none(tmp_path):
    """Kein Backup möglich → None statt Exception: der App-Start darf nie am
    Backup scheitern (ohne Verbindung, DB-Datei fehlt, „backups" ist eine Datei)."""
    db_path = tmp_path / "app.db"
    conn = _make_backup_source_db(db_path)
    try:
        assert backup_database_daily(None, str(db_path)) is None
        assert backup_database_daily(conn, str(tmp_path / "fehlt.db")) is None
        assert not (tmp_path / "backups").exists()
        (tmp_path / "backups").write_text("blockiert")
        assert backup_database_daily(conn, str(db_path)) is None
    finally:
        conn.close()
    assert (tmp_path / "backups").read_text() == "blockiert"


def test_backup_shared_folder_two_dbs_same_name(tmp_path):
    """Zwei gleichnamige DBs (zwei Installationen) sichern in EINEN Ordner:
    beide bekommen ihr Tages-Backup, die Rotation der einen löscht nie die
    Backups der anderen; alte Namen ohne Kennung bleiben dort liegen."""
    shared = tmp_path / "netz" / "backups"
    shared.mkdir(parents=True)
    (shared / "wotiti-2020-01-01.db").write_bytes(b"alt-unklar")  # Altname: nicht zuordenbar
    paths = [tmp_path / "pc1" / "wotiti.db", tmp_path / "pc2" / "wotiti.db"]
    conns = []
    for p in paths:
        p.parent.mkdir()
        conns.append(_make_backup_source_db(p))
    try:
        t1 = backup_database_daily(conns[0], str(paths[0]), keep=1, backup_dir=str(shared))
        t2 = backup_database_daily(conns[1], str(paths[1]), keep=1, backup_dir=str(shared))
        # Alte Backups beider Installationen anlegen, dann erneut rotieren.
        tag1 = os.path.basename(t1)[len("wotiti-") : -len("-2020-01-01.db")]
        tag2 = os.path.basename(t2)[len("wotiti-") : -len("-2020-01-01.db")]
        (shared / f"wotiti-{tag1}-2020-01-02.db").write_bytes(b"alt1")
        (shared / f"wotiti-{tag2}-2020-01-02.db").write_bytes(b"alt2")
        assert backup_database_daily(conns[0], str(paths[0]), keep=1, backup_dir=str(shared)) == t1
    finally:
        for c in conns:
            c.close()

    assert t1 != t2 and tag1 != tag2
    assert os.path.isfile(t1) and os.path.isfile(t2)
    assert t1.endswith(f"-{_today()}.db") and t2.endswith(f"-{_today()}.db")
    assert not (shared / f"wotiti-{tag1}-2020-01-02.db").exists()  # eigenes Altes rotiert
    assert (shared / f"wotiti-{tag2}-2020-01-02.db").exists()  # fremdes bleibt
    assert (shared / "wotiti-2020-01-01.db").exists()  # Altname ohne Kennung bleibt


def test_backup_shared_folder_same_path_two_machines(tmp_path, monkeypatch):
    """Gleicher DB-Pfad auf zwei Rechnern (gleicher Nutzername): die Kennung
    enthält den Rechnernamen — der zweite PC überspringt sein Backup nicht."""
    db_path = tmp_path / "wotiti.db"
    shared = tmp_path / "shared"
    conn = _make_backup_source_db(db_path)
    try:
        monkeypatch.setattr(platform, "node", lambda: "PC-EINS")
        a = backup_database_daily(conn, str(db_path), backup_dir=str(shared))
        monkeypatch.setattr(platform, "node", lambda: "PC-ZWEI")
        b = backup_database_daily(conn, str(db_path), backup_dir=str(shared))
    finally:
        conn.close()
    assert a != b
    assert len(list(shared.glob("wotiti-*.db"))) == 2
