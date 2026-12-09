from __future__ import annotations

import glob
import logging
import os
import re
import sqlite3
from datetime import datetime, timedelta
from itertools import groupby
from sqlite3 import Error

from utils import DATABASE_PATH, elapsed_seconds

logger = logging.getLogger(__name__)

# Konstanten für Datumsformate
TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S"
DATE_FORMAT = "%Y-%m-%d"
# In der ``events.date``-Spalte verwendete UI-Darstellung (Tag-Reiter, Listbox).
UI_DATE_FORMAT = "%d-%m-%Y"


def create_connection(db_file: str = DATABASE_PATH) -> sqlite3.Connection | None:
    """Create a database connection to the SQLite database specified by db_file.

    Setzt Robustheits-Pragmas auf jeder neuen Verbindung:

    - ``journal_mode=WAL``: crash-sicheres Schreiben, Leser blockieren
      Schreiber nicht. WAL ist dateipersistent, aber abwärtskompatibel
      (SQLite >= 3.7). **Rollback bei Bedarf:** einmalig
      ``PRAGMA journal_mode=DELETE`` auf der Datenbank ausführen — die Datei
      ist danach wieder im klassischen Rollback-Journal-Format.
    - ``synchronous=NORMAL``: empfohlene Paarung mit WAL (schnell, in WAL
      dennoch konsistent nach Crash).
    - ``foreign_keys=ON``: erzwingt referenzielle Integrität der
      ``user_id``-Verweise. Bestandsdaten wurden per
      ``PRAGMA foreign_key_check`` geprüft (keine Verletzungen).

    Schlägt das Setzen der Pragmas fehl (z. B. Netzlaufwerk ohne
    WAL-Unterstützung), bleibt die Verbindung trotzdem nutzbar.
    """
    try:
        directory = os.path.dirname(db_file)
        if not os.path.exists(directory):
            os.makedirs(directory)
            logger.debug("Directory '%s' created.", directory)

        conn = sqlite3.connect(db_file)
        try:
            row = conn.execute("PRAGMA journal_mode=WAL").fetchone()
            if row and str(row[0]).lower() != "wal":
                # sqlite fällt still auf den alten Modus zurück (z. B. auf
                # Dateisystemen ohne mmap/Locking) — sichtbar machen.
                logger.warning("WAL nicht aktivierbar (journal_mode=%s); Verbindung bleibt nutzbar.", row[0])
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
        except Error as e:
            logger.warning("DB-Pragmas konnten nicht gesetzt werden: %s", e)
        logger.debug("Database connection created successfully.")
        return conn
    except Error as e:
        logger.error("Error creating database connection: %s", e)
        return None


def _backup_db_tag(db_path: str) -> str:
    """Kurze, stabile Kennung einer DB-Installation (Rechnername + Pfad).

    Unterscheidet gleichnamige Datenbanken verschiedener Ordner oder PCs, die
    in einen gemeinsamen Backup-Ordner sichern. Groß-/Kleinschreibung des
    Pfads zählt unter Windows nicht (``normcase``).
    """
    import hashlib
    import platform

    key = f"{platform.node().lower()}|{os.path.normcase(os.path.abspath(db_path))}"
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:8]


def backup_database_daily(
    conn: sqlite3.Connection | None, db_path: str, keep: int = 7, backup_dir: str = ""
) -> str | None:
    """Tägliches DB-Backup mit Rotation — still, ohne UI-Element.

    Legt höchstens einmal pro Kalendertag über die sqlite3-Backup-API eine
    konsistente Kopie unter ``<db-verzeichnis>/backups/<name>-YYYY-MM-DD.db``
    an (WAL-sicher — ein nacktes Datei-Copy könnte den WAL-Anteil verlieren).
    Existiert das heutige Backup bereits, passiert nichts (idempotent, z. B.
    bei mehreren App-Starts am selben Tag). Danach werden nur die jüngsten
    ``keep`` Backups DIESER Datenbank behalten, ältere gelöscht — Backups
    anderer Datenbanken im selben Ordner bleiben unberührt. ``backup_dir``
    (Einstellung) ersetzt den Standardordner, z. B. durch ein Netzlaufwerk.

    Eigener Ordner (``backup_dir``) kann geteilt sein — mehrere Installationen
    mit gleichnamiger DB (``wotiti.db`` auf zwei PCs) würden sich dort sonst
    gegenseitig rotieren, und die zweite übersprünge ihr Tages-Backup, weil
    „heute" schon existiert. Dort heißen Backups daher
    ``<name>-<kennung>-YYYY-MM-DD.db`` (Kennung = Hash aus Rechnername und
    DB-Pfad, siehe ``_backup_db_tag``). Alte Namen ohne Kennung sind dort
    nicht eindeutig zuzuordnen und bleiben liegen; im Standardordner neben
    der DB (eindeutig: ein Dateiname je Ordner) bleibt das alte Schema.

    Fehler werden nur geloggt (Rückgabe ``None``): ein fehlgeschlagenes
    Backup darf den App-Start nie verhindern.

    Rückgabe: Pfad des heutigen Backups, ``None`` bei Fehler oder ohne DB.
    """
    if conn is None or not db_path or not os.path.isfile(db_path):
        return None
    try:
        base_dir = os.path.dirname(os.path.abspath(db_path))
        stem = os.path.splitext(os.path.basename(db_path))[0]
        default_dir = os.path.join(base_dir, "backups")
        backup_dir = backup_dir or default_dir
        if os.path.normcase(os.path.abspath(backup_dir)) != os.path.normcase(default_dir):
            stem = f"{stem}-{_backup_db_tag(db_path)}"
        target = os.path.join(backup_dir, f"{stem}-{datetime.now().strftime('%Y-%m-%d')}.db")
        if not os.path.exists(target):
            os.makedirs(backup_dir, exist_ok=True)
            # Erst in eine Temp-Datei sichern, dann atomar umbenennen: ein
            # Abbruch mittendrin hinterließe sonst ein kaputtes Tages-Backup,
            # das die Existenz-Prüfung oben fälschlich als „erledigt" wertet.
            tmp_target = target + ".tmp"
            dst = sqlite3.connect(tmp_target)
            try:
                conn.backup(dst)
            finally:
                dst.close()
            os.replace(tmp_target, target)
            logger.info("Tages-Backup angelegt: %s", target)
        # Rotation: Dateinamen sortieren lexikografisch = chronologisch
        # (YYYY-MM-DD); glob.escape schützt Sonderzeichen im DB-Namen.
        pattern = glob.escape(os.path.join(backup_dir, f"{stem}-")) + "????-??-??.db"
        backups = sorted(glob.glob(pattern))
        for old in backups[:-keep] if keep > 0 else backups:
            try:
                os.remove(old)
                logger.info("Altes Backup rotiert: %s", old)
            except OSError as e:
                logger.warning("Altes Backup konnte nicht gelöscht werden (%s): %s", old, e)
        return target
    except Exception as e:  # noqa: BLE001
        logger.warning("Tägliches DB-Backup fehlgeschlagen: %s", e)
        return None


def execute_sql(conn: sqlite3.Connection | None, sql_statement: str, params: tuple | None = None) -> bool:
    """Execute SQL statement with error handling."""
    if conn is None:
        logger.error("No database connection.")
        return False

    cursor = None
    try:
        cursor = conn.cursor()
        if params:
            cursor.execute(sql_statement, params)
        else:
            cursor.execute(sql_statement)
        conn.commit()
        return True
    except Error as e:
        logger.error("Error executing SQL: %s", e)
        return False
    finally:
        if cursor is not None:
            cursor.close()


def create_main_table(conn: sqlite3.Connection) -> bool:
    """Create the main table in the SQLite database."""
    sql_create_main_table = """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL
        );
    """
    success = execute_sql(conn, sql_create_main_table)
    if success:
        logger.debug("Main table created successfully.")
        _migrate_archived_column(conn, "users")
        create_events_table(conn)
        create_break_events_table(conn)
        create_projects_table(conn)
        create_daily_notes_table(conn)
        create_app_state_table(conn)
        create_absences_table(conn)
    return success


def _migrate_archived_column(conn: sqlite3.Connection, table: str) -> None:
    """Ergänzt die ``archived``-Spalte (0/1) idempotent (Bestands-DBs).

    Archivierte Benutzer/Projekte verschwinden nur aus den Auswahl-Listen —
    ihre Daten (Events, Notizen, Statistik) bleiben vollständig erhalten.
    """
    if table not in ("users", "projects"):
        return
    try:
        cursor = conn.cursor()
        cursor.execute(f"PRAGMA table_info({table})")
        existing = {row[1] for row in cursor.fetchall()}
        if "archived" not in existing:
            cursor.execute(f"ALTER TABLE {table} ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")
        conn.commit()
        cursor.close()
    except Error as e:
        logger.warning("archived-Migration für %s fehlgeschlagen: %s", table, e)


def create_events_table(conn: sqlite3.Connection) -> bool:
    """Create the centralized events table in the SQLite database."""
    sql_create_events_table = """
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            project TEXT NOT NULL,
            event_type TEXT CHECK(event_type IN ('start', 'stop')),
            timestamp DATETIME NOT NULL,
            date TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id)
        );
    """
    success = execute_sql(conn, sql_create_events_table)
    if success:
        execute_sql(conn, "CREATE INDEX IF NOT EXISTS idx_events_user_id ON events(user_id);")
        execute_sql(conn, "CREATE INDEX IF NOT EXISTS idx_events_timestamp ON events(timestamp);")
        execute_sql(conn, "CREATE INDEX IF NOT EXISTS idx_events_project_user ON events(project, user_id);")
        # Häufiger Filter: Listbox-Tagessicht und Tagesdauer-Berechnung.
        execute_sql(conn, "CREATE INDEX IF NOT EXISTS idx_events_user_date ON events(user_id, date);")
        # Timestamp-Range-Queries der Dauer-/Wochenberechnung (siehe _timestamp_window).
        execute_sql(conn, "CREATE INDEX IF NOT EXISTS idx_events_user_ts ON events(user_id, timestamp);")
    return success


def create_break_events_table(conn: sqlite3.Connection) -> bool:
    """Create the break events table in the SQLite database."""
    sql_create_break_events_table = """
        CREATE TABLE IF NOT EXISTS break_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            project TEXT NOT NULL,
            break_kind TEXT NOT NULL CHECK(break_kind IN ('short', 'long', 'manual')),
            started_at DATETIME NOT NULL,
            ended_at DATETIME,
            duration_seconds INTEGER CHECK(duration_seconds IS NULL OR duration_seconds >= 0),
            is_auto INTEGER NOT NULL DEFAULT 1 CHECK(is_auto IN (0, 1)),
            source TEXT NOT NULL DEFAULT 'pomodoro_break',
            pomodoro_cycle INTEGER,
            work_interval_minutes INTEGER,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id)
        );
    """
    success = execute_sql(conn, sql_create_break_events_table)
    if success:
        execute_sql(
            conn, "CREATE INDEX IF NOT EXISTS idx_break_events_user_started ON break_events(user_id, started_at);"
        )
        execute_sql(conn, "CREATE INDEX IF NOT EXISTS idx_break_events_project ON break_events(project);")
        execute_sql(conn, "CREATE INDEX IF NOT EXISTS idx_break_events_open ON break_events(user_id, ended_at);")
        # Migrate existing tables that lack the new columns.
        _migrate_break_events_columns(conn)
    return success


def _migrate_break_events_columns(conn: sqlite3.Connection) -> None:
    """Add pomodoro_cycle and work_interval_minutes if missing (existing DBs)."""
    try:
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(break_events)")
        existing = {row[1] for row in cursor.fetchall()}
        if "pomodoro_cycle" not in existing:
            cursor.execute("ALTER TABLE break_events ADD COLUMN pomodoro_cycle INTEGER")
        if "work_interval_minutes" not in existing:
            cursor.execute("ALTER TABLE break_events ADD COLUMN work_interval_minutes INTEGER")
        conn.commit()
        cursor.close()
    except Error as e:
        logger.warning("break_events column migration: %s", e)


def create_projects_table(conn: sqlite3.Connection) -> bool:
    """Create the projects table in the SQLite database."""
    sql_create_projects_table = """
        CREATE TABLE IF NOT EXISTS projects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
    """
    success = execute_sql(conn, sql_create_projects_table)
    if success:
        _migrate_archived_column(conn, "projects")
    return success


def create_daily_notes_table(conn: sqlite3.Connection) -> bool:
    """Create the daily_notes table (Notiz + Übertragungs-Status je Nutzer/Projekt/Tag).

    Hält pro (user, project, day) eine kurze Notiz sowie den Status, ob die Zeit
    bereits manuell ins Firmensystem übertragen wurde (``transferred`` +
    ``transferred_at``). Das ``date`` wird im ISO-Format ``%Y-%m-%d`` gespeichert
    (eindeutig sortierbar) — die UI konvertiert ihr ``%d-%m-%Y`` an der Grenze.
    """
    sql_create_daily_notes_table = """
        CREATE TABLE IF NOT EXISTS daily_notes (
            user_id INTEGER NOT NULL,
            project TEXT NOT NULL,
            date TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            transferred INTEGER NOT NULL DEFAULT 0 CHECK(transferred IN (0, 1)),
            transferred_at TEXT,
            PRIMARY KEY (user_id, project, date),
            FOREIGN KEY (user_id) REFERENCES users(id)
        );
    """
    success = execute_sql(conn, sql_create_daily_notes_table)
    if success:
        _migrate_daily_notes_columns(conn)
    return success


def _migrate_daily_notes_columns(conn: sqlite3.Connection) -> None:
    """Add transferred/transferred_at if missing (frühere note-only DBs)."""
    try:
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(daily_notes)")
        existing = {row[1] for row in cursor.fetchall()}
        if "transferred" not in existing:
            cursor.execute("ALTER TABLE daily_notes ADD COLUMN transferred INTEGER NOT NULL DEFAULT 0")
        if "transferred_at" not in existing:
            cursor.execute("ALTER TABLE daily_notes ADD COLUMN transferred_at TEXT")
        conn.commit()
        cursor.close()
    except Error as e:
        logger.warning("daily_notes column migration: %s", e)


def create_app_state_table(conn: sqlite3.Connection) -> bool:
    """Create the app_state key-value table (z. B. ``last_seen``-Heartbeat).

    Rein additiv (``CREATE TABLE IF NOT EXISTS``): Bestands-DBs bekommen die
    Tabelle beim ersten Start mit dieser Version; eine Alt-DB ohne die Tabelle
    bleibt voll nutzbar, weil alle Zugriffe darauf geguardet sind.
    """
    sql_create_app_state_table = """
        CREATE TABLE IF NOT EXISTS app_state (
            key TEXT PRIMARY KEY,
            value TEXT
        );
    """
    return execute_sql(conn, sql_create_app_state_table)


# Abwesenheiten (Urlaub/Krank/Frei) je Nutzer und Tag.
ABSENCE_KINDS = ("urlaub", "krank", "frei")


def create_absences_table(conn: sqlite3.Connection) -> bool:
    """Create the absences table (eine Abwesenheit je Nutzer und Tag).

    ``kind``: ``urlaub`` / ``krank`` / ``frei`` (Gleitzeittag); ``fraction``
    1.0 = ganzer, 0.5 = halber Tag. ``date`` im ISO-Format ``%Y-%m-%d``.
    Rein additiv (``CREATE TABLE IF NOT EXISTS``) — Bestands-DBs bekommen die
    Tabelle beim nächsten Öffnen.
    """
    sql_create_absences_table = """
        CREATE TABLE IF NOT EXISTS absences (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            date TEXT NOT NULL,
            kind TEXT NOT NULL CHECK(kind IN ('urlaub', 'krank', 'frei')),
            fraction REAL NOT NULL DEFAULT 1.0 CHECK(fraction IN (0.5, 1.0)),
            note TEXT NOT NULL DEFAULT '',
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (user_id, date),
            FOREIGN KEY (user_id) REFERENCES users(id)
        );
    """
    return execute_sql(conn, sql_create_absences_table)


def _iso(day) -> str:
    return day if isinstance(day, str) else day.strftime(DATE_FORMAT)


def replace_absences(
    conn: sqlite3.Connection | None,
    user: str,
    dates: list,
    values: dict[str, tuple],
) -> bool:
    """Setzt die Abwesenheiten für ``dates`` in EINER Transaktion.

    ``values``: ``{iso: (kind, fraction[, note])}``; Tage aus ``dates`` ohne
    Eintrag in ``values`` werden gelöscht. Bestehende Einträge werden
    überschrieben. Gemeinsamer Kern für Eintragen, Entfernen und Rückgängig.
    """
    if not conn or not user:
        return False
    user_id = check_user(conn, user)
    if user_id is None:
        return False
    try:
        with conn:
            cur = conn.cursor()
            for day in dates:
                iso = _iso(day)
                val = values.get(iso)
                if val is None:
                    cur.execute("DELETE FROM absences WHERE user_id = ? AND date = ?", (user_id, iso))
                    continue
                kind, fraction = val[0], float(val[1])
                note = (val[2] if len(val) > 2 else "") or ""
                if kind not in ABSENCE_KINDS or fraction not in (0.5, 1.0):
                    raise ValueError(f"Ungültige Abwesenheit: {kind!r}/{fraction!r}")
                cur.execute(
                    "INSERT INTO absences(user_id, date, kind, fraction, note) VALUES(?, ?, ?, ?, ?) "
                    "ON CONFLICT(user_id, date) DO UPDATE SET kind = excluded.kind, "
                    "fraction = excluded.fraction, note = excluded.note",
                    (user_id, iso, kind, fraction, note.strip()),
                )
        return True
    except (Error, ValueError) as e:
        logger.error("Error saving absences for %s: %s", user, e)
        return False


def set_absence(
    conn: sqlite3.Connection | None, user: str, date, kind: str, fraction: float = 1.0, note: str = ""
) -> bool:
    """Trägt eine Abwesenheit für ``date`` ein (überschreibt eine vorhandene)."""
    iso = _iso(date)
    return replace_absences(conn, user, [iso], {iso: (kind, fraction, note)})


def delete_absence(conn: sqlite3.Connection | None, user: str, date) -> bool:
    """Entfernt die Abwesenheit an ``date`` (kein Eintrag = kein Fehler)."""
    return replace_absences(conn, user, [_iso(date)], {})


def get_first_event_date(conn: sqlite3.Connection | None, user: str):
    """Datum des ersten erfassten Ereignisses von ``user`` (oder None).

    Für die »fehlt«-Erinnerung: Tage vor dem ersten Eintrag sind kein
    vergessener Eintrag (neuer Benutzer, frische Datenbank).
    """
    if not conn or not user:
        return None
    try:
        row = conn.execute(
            "SELECT MIN(e.timestamp) FROM events e JOIN users u ON u.id = e.user_id WHERE u.name = ?",
            (user,),
        ).fetchone()
    except sqlite3.Error:
        logger.exception("Erstes Ereignis für %s nicht lesbar", user)
        return None
    if not row or not row[0]:
        return None
    try:
        return datetime.strptime(str(row[0])[:10], DATE_FORMAT).date()
    except ValueError:
        return None


def get_absences_for_range(
    conn: sqlite3.Connection | None, user: str, start, end, with_note: bool = False
) -> dict[str, tuple]:
    """``{iso: (kind, fraction)}`` für ``start..end`` (inkl.) — EIN Query.

    ``with_note=True`` liefert ``(kind, fraction, note)`` (Dialog/Rückgängig).
    Ohne Tabelle (sehr alte DB, nicht migriert) oder bei Fehlern: ``{}``.
    """
    if not conn or not user:
        return {}
    cur = None
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT a.date, a.kind, a.fraction, a.note FROM absences a JOIN users u ON u.id = a.user_id "
            "WHERE u.name = ? AND a.date >= ? AND a.date <= ?",
            (user, _iso(start), _iso(end)),
        )
        if with_note:
            return {row[0]: (row[1], float(row[2]), row[3] or "") for row in cur.fetchall()}
        return {row[0]: (row[1], float(row[2])) for row in cur.fetchall()}
    except Error as e:
        logger.warning("Abwesenheiten konnten nicht gelesen werden (%s): %s", user, e)
        return {}
    finally:
        if cur is not None:
            cur.close()


def write_heartbeat(conn: sqlite3.Connection | None, timestamp: datetime | None = None) -> bool:
    """Persistiert den ``last_seen``-Heartbeat (App lebt, Session offen).

    Wird vom Timer-Tick ca. minütlich aufgerufen; nach Absturz/SIGKILL schließt
    ``close_stale_sessions`` verwaiste Starts auf diesen Zeitpunkt statt mit
    Null-Dauer. Alt-DB ohne ``app_state``-Tabelle: stiller No-Op (False).
    """
    if not conn:
        return False
    ts = (timestamp or datetime.now()).strftime(TIMESTAMP_FORMAT)
    cursor = None
    try:
        cursor = conn.cursor()
        cursor.execute("INSERT OR REPLACE INTO app_state (key, value) VALUES ('last_seen', ?)", (ts,))
        conn.commit()
        return True
    except Error as e:
        logger.debug("Heartbeat nicht geschrieben (Alt-DB ohne app_state?): %s", e)
        return False
    finally:
        if cursor is not None:
            cursor.close()


def read_heartbeat(conn: sqlite3.Connection | None) -> datetime | None:
    """Liest den letzten ``last_seen``-Heartbeat.

    ``None`` bei fehlender ``app_state``-Tabelle (Alt-DB), fehlendem oder
    unlesbarem Wert.
    """
    if not conn:
        return None
    cursor = None
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT value FROM app_state WHERE key = 'last_seen'")
        row = cursor.fetchone()
        if not row or not row[0]:
            return None
        return datetime.strptime(row[0], TIMESTAMP_FORMAT)
    except (Error, ValueError) as e:
        logger.debug("Heartbeat nicht lesbar (Alt-DB ohne app_state?): %s", e)
        return None
    finally:
        if cursor is not None:
            cursor.close()


def clear_heartbeat(conn: sqlite3.Connection | None) -> bool:
    """Entfernt den ``last_seen``-Heartbeat.

    Aufgerufen nach sauberem Beenden sowie nach dem Verbrauch durch
    ``close_stale_sessions`` — ein Heartbeat gilt immer nur für den einen
    unsauber beendeten Lauf, sonst könnte ein veralteter ``last_seen`` später
    einen manuell nachgetragenen offenen Start künstlich verlängern.
    """
    if not conn:
        return False
    cursor = None
    try:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM app_state WHERE key = 'last_seen'")
        conn.commit()
        return True
    except Error as e:
        logger.debug("Heartbeat nicht gelöscht (Alt-DB ohne app_state?): %s", e)
        return False
    finally:
        if cursor is not None:
            cursor.close()


def _DAILY_META_DEFAULT() -> dict:  # noqa: N802
    return {"note": "", "transferred": False, "transferred_at": None}


def get_daily_meta(conn: sqlite3.Connection | None, user: str, project: str, date_iso: str) -> dict:
    """Liefert {note, transferred, transferred_at} für (user, project, date_iso)."""
    if not conn or not user or not project or not date_iso:
        return _DAILY_META_DEFAULT()
    cur = None
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT n.note, n.transferred, n.transferred_at
            FROM daily_notes n
            JOIN users u ON u.id = n.user_id
            WHERE u.name = ? AND n.project = ? AND n.date = ?
        """,
            (user, project, date_iso),
        )
        row = cur.fetchone()
        if not row:
            return _DAILY_META_DEFAULT()
        return {"note": row[0] or "", "transferred": bool(row[1]), "transferred_at": row[2]}
    except Error as e:
        logger.error("Error fetching daily meta (%s/%s/%s): %s", user, project, date_iso, e)
        return _DAILY_META_DEFAULT()
    finally:
        if cur is not None:
            cur.close()


def _apply_transferred_row(cur, user_id: int, project: str, date_iso: str, transferred: bool, transferred_at) -> int:
    """Setzt/entfernt den Übertragen-Status EINER Zeile (gemeinsamer Kern).

    Bereits übertragene Zeilen behalten beim erneuten Setzen ihr ursprüngliches
    ``transferred_at`` (kein Überschreiben des Übertragungsdatums). Beim
    Entfernen werden leere Zeilen (keine Notiz) aufgeräumt. Läuft in der
    Transaktion des Aufrufers; Rückgabe: tatsächlich geänderte Zeilen.
    """
    if transferred:
        cur.execute(
            "INSERT OR IGNORE INTO daily_notes(user_id, project, date) VALUES(?, ?, ?)",
            (user_id, project, date_iso),
        )
        cur.execute(
            "UPDATE daily_notes SET transferred = 1, transferred_at = ? "
            "WHERE user_id = ? AND project = ? AND date = ? AND transferred = 0",
            (transferred_at, user_id, project, date_iso),
        )
        return max(cur.rowcount, 0)
    cur.execute(
        "UPDATE daily_notes SET transferred = 0, transferred_at = NULL "
        "WHERE user_id = ? AND project = ? AND date = ? AND transferred = 1",
        (user_id, project, date_iso),
    )
    changed = max(cur.rowcount, 0)
    # Leere Zeile (keine Notiz, nicht übertragen) wieder löschen.
    cur.execute(
        "DELETE FROM daily_notes WHERE user_id = ? AND project = ? AND date = ? AND note = '' AND transferred = 0",
        (user_id, project, date_iso),
    )
    return changed


def _upsert_daily_field(
    conn: sqlite3.Connection,
    user: str,
    project: str,
    date_iso: str,
    *,
    note: str | None = None,
    transferred: bool | None = None,
    transferred_at: str | None = None,
) -> bool:
    """Aktualisiert einzelne Felder einer daily_notes-Zeile und räumt leere Zeilen auf.

    Eine Zeile mit leerer Notiz UND ``transferred=0`` wird entfernt (kein Müll).
    """
    user_id = check_user(conn, user)
    if user_id is None:
        return False
    with conn:
        cur = conn.cursor()
        # Zeile sicherstellen (Defaults: note='', transferred=0).
        cur.execute(
            "INSERT OR IGNORE INTO daily_notes(user_id, project, date) VALUES(?, ?, ?)",
            (user_id, project, date_iso),
        )
        if note is not None:
            cur.execute(
                "UPDATE daily_notes SET note = ? WHERE user_id = ? AND project = ? AND date = ?",
                (note, user_id, project, date_iso),
            )
        if transferred is not None:
            _apply_transferred_row(cur, user_id, project, date_iso, bool(transferred), transferred_at)
        # Leere Zeile (keine Notiz, nicht übertragen) wieder löschen.
        cur.execute(
            "DELETE FROM daily_notes WHERE user_id = ? AND project = ? AND date = ? AND note = '' AND transferred = 0",
            (user_id, project, date_iso),
        )
    return True


def set_daily_note(conn: sqlite3.Connection | None, user: str, project: str, date_iso: str, note: str) -> bool:
    """Speichert die Notiz; der Übertragungs-Status bleibt unangetastet."""
    if not conn or not user or not project or not date_iso:
        return False
    try:
        return _upsert_daily_field(conn, user, project, date_iso, note=(note or "").strip())
    except Error as e:
        logger.error("Error saving daily note (%s/%s/%s): %s", user, project, date_iso, e)
        return False


def set_daily_transferred(
    conn: sqlite3.Connection | None,
    user: str,
    project: str,
    date_iso: str,
    transferred: bool,
    transferred_at: str | None = None,
) -> bool:
    """Setzt/entfernt den »ins Firmensystem übertragen«-Status; Notiz bleibt erhalten."""
    if not conn or not user or not project or not date_iso:
        return False
    try:
        return _upsert_daily_field(
            conn, user, project, date_iso, transferred=bool(transferred), transferred_at=transferred_at
        )
    except Error as e:
        logger.error("Error saving daily transfer (%s/%s/%s): %s", user, project, date_iso, e)
        return False


def set_daily_transferred_bulk(
    conn: sqlite3.Connection | None,
    user: str,
    items: list[tuple[str, str]],
    transferred: bool,
    transferred_at: str | None = None,
) -> int:
    """Setzt/entfernt den Übertragen-Status für mehrere (project, date_iso)-Paare.

    Eine Transaktion für den ganzen Batch (Tages-/Wochen-Häkchen der
    Wochenansicht). Gleicher Zeilen-Kern wie :func:`set_daily_transferred`
    (:func:`_apply_transferred_row`): bereits übertragene Zeilen behalten ihr
    ``transferred_at``, beim Entfernen werden leere Zeilen aufgeräumt.

    Rückgabe: Anzahl tatsächlich geänderter Zeilen (0 bei Fehler/leerem Input).
    """
    if not conn or not user or not items:
        return 0
    user_id = check_user(conn, user)
    if user_id is None:
        return 0
    changed = 0
    try:
        with conn:
            cur = conn.cursor()
            for project, date_iso in items:
                if not project or not date_iso:
                    continue
                changed += _apply_transferred_row(cur, user_id, project, date_iso, transferred, transferred_at)
    except Error as e:
        logger.error("Error bulk-saving daily transfer for %s (%d items): %s", user, len(items), e)
        return 0
    return changed


def get_daily_meta_for_range(
    conn: sqlite3.Connection | None, user: str, date_iso_list: list[str]
) -> dict[tuple[str, str], dict]:
    """Liefert {(project, date): {note, transferred, transferred_at}} für die ISO-Tage.

    Ein Batch-Query für die Wochenansicht (vermeidet N Einzelabfragen im
    Hover-Pfad).
    """
    if not conn or not user or not date_iso_list:
        return {}
    cur = None
    try:
        cur = conn.cursor()
        placeholders = ",".join("?" for _ in date_iso_list)
        cur.execute(
            f"""
            SELECT n.project, n.date, n.note, n.transferred, n.transferred_at
            FROM daily_notes n
            JOIN users u ON u.id = n.user_id
            WHERE u.name = ? AND n.date IN ({placeholders})
        """,
            (user, *date_iso_list),
        )
        return {
            (row[0], row[1]): {"note": row[2] or "", "transferred": bool(row[3]), "transferred_at": row[4]}
            for row in cur.fetchall()
        }
    except Error as e:
        logger.error("Error fetching daily meta range for %s: %s", user, e)
        return {}
    finally:
        if cur is not None:
            cur.close()


def migrate_legacy_user_tables(conn: sqlite3.Connection | None) -> bool:
    """Migrate legacy {name}_events tables into the centralized events table."""
    if conn is None:
        return False

    if not create_events_table(conn):
        return False

    cursor = None
    try:
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS migration_log (
                table_name TEXT PRIMARY KEY,
                migrated_at DATETIME NOT NULL
            );
        """)
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE '%_events';")
        tables = [row[0] for row in cursor.fetchall()]
        pattern = re.compile(r"^[A-Za-z0-9_]+_events$")
        # Tabellen, die zwar dem Pattern entsprechen, aber kein Legacy-User-Schema sind.
        non_legacy_tables = {"events", "sqlite_sequence", "break_events"}
        legacy_required_cols = {"project", "event_type", "timestamp", "date"}

        for table_name in tables:
            if table_name in non_legacy_tables:
                continue
            if not pattern.match(table_name):
                continue

            # Defensiv: nur migrieren, wenn die Legacy-Spalten wirklich vorhanden sind.
            cursor.execute(f'PRAGMA table_info("{table_name}")')
            cols = {row[1] for row in cursor.fetchall()}
            if not legacy_required_cols.issubset(cols):
                logger.debug(
                    "Skip Migration für %s: fehlende Spalten %s",
                    table_name,
                    legacy_required_cols - cols,
                )
                continue

            cursor.execute("SELECT 1 FROM migration_log WHERE table_name = ?;", (table_name,))
            if cursor.fetchone() is not None:
                continue

            # User-Auflösung VOR der Kopier-Transaktion (check_user committet
            # für sich — mitten in der Kopie würde das Teilzustände persistieren).
            user_name = table_name[:-7]
            user_id = check_user(conn, user_name)
            if user_id is None:
                continue

            # Kopie + Migrations-Marker atomar je Tabelle: entweder landen
            # Events UND Marker in der DB oder (bei Fehler) keines von beiden —
            # sonst könnten Events ohne Marker doppelt migriert werden.
            with conn:
                cursor.execute(
                    f"""
                    INSERT INTO events (user_id, project, event_type, timestamp, date)
                    SELECT ?, project, event_type, timestamp, date
                    FROM "{table_name}"
                """,
                    (user_id,),
                )
                cursor.execute(
                    "INSERT INTO migration_log (table_name, migrated_at) VALUES (?, ?);",
                    (table_name, datetime.now().strftime(TIMESTAMP_FORMAT)),
                )

        return True
    except Error as e:
        logger.error("Error migrating legacy tables: %s", e)
        return False
    finally:
        if cursor is not None:
            cursor.close()


def check_user(conn: sqlite3.Connection | None, name: str) -> int | None:
    """Insert a new user into the main table if not already exists. Returns user_id."""
    if not name or not conn:
        logger.debug("Invalid user name or connection.")
        return None
    name = name.strip()
    if not name:
        return None

    cur = None
    try:
        cur = conn.cursor()
        cur.execute("SELECT id FROM users WHERE name = ?", (name,))
        user = cur.fetchone()

        if user is None:
            cur.execute("INSERT INTO users(name) VALUES(?)", (name,))
            conn.commit()
            user_id = cur.lastrowid
            logger.info("User '%s' created.", name)
            return user_id

        return user[0]
    except Error as e:
        logger.error("Error checking user: %s", e)
        return None
    finally:
        if cur is not None:
            cur.close()


def check_project(conn: sqlite3.Connection | None, name: str) -> int | None:
    """Insert a new project if not already exists. Returns project_id."""
    if not name or not conn:
        logger.debug("Invalid project name or connection.")
        return None
    name = name.strip()
    if not name:
        return None

    cur = None
    try:
        cur = conn.cursor()
        cur.execute("SELECT id FROM projects WHERE name = ?", (name,))
        project = cur.fetchone()

        if project is None:
            cur.execute("INSERT INTO projects(name) VALUES(?)", (name,))
            conn.commit()
            project_id = cur.lastrowid
            logger.info("Project '%s' created.", name)
            return project_id

        return project[0]
    except Error as e:
        logger.error("Error checking project: %s", e)
        return None
    finally:
        if cur is not None:
            cur.close()


def get_all_users(conn: sqlite3.Connection | None, include_archived: bool = False) -> list[str]:
    """Return list of user names; archivierte werden standardmäßig ausgeblendet."""
    if not conn:
        return []
    cur = None
    try:
        cur = conn.cursor()
        if include_archived:
            cur.execute("SELECT name FROM users ORDER BY name")
        else:
            cur.execute("SELECT name FROM users WHERE archived = 0 ORDER BY name")
        return [row[0] for row in cur.fetchall()]
    except Error as e:
        logger.error("Error reading users: %s", e)
        return []
    finally:
        if cur is not None:
            cur.close()


def get_all_projects(conn: sqlite3.Connection | None, include_archived: bool = False) -> list[str]:
    """Return list of project names; archivierte werden standardmäßig ausgeblendet."""
    if not conn:
        return []
    cur = None
    try:
        cur = conn.cursor()
        if include_archived:
            cur.execute("SELECT name FROM projects ORDER BY name")
        else:
            cur.execute("SELECT name FROM projects WHERE archived = 0 ORDER BY name")
        return [row[0] for row in cur.fetchall()]
    except Error as e:
        logger.error("Error reading projects: %s", e)
        return []
    finally:
        if cur is not None:
            cur.close()


def set_archived(conn: sqlite3.Connection | None, kind: str, name: str, archived: bool) -> bool:
    """Setzt/entfernt das Archiv-Flag für einen Benutzer (kind='user') oder ein Projekt.

    Archivieren blendet den Eintrag nur aus den Auswahl-Listen aus — sämtliche
    Daten (Events, Notizen, Statistik) bleiben unangetastet und Historie/
    Auswertung zeigen ihn weiterhin.
    """
    if not conn or not name or kind not in ("user", "project"):
        return False
    table = "users" if kind == "user" else "projects"
    try:
        with conn:
            cur = conn.cursor()
            cur.execute(f"UPDATE {table} SET archived = ? WHERE name = ?", (1 if archived else 0, name))
            return cur.rowcount > 0
    except Error as e:
        logger.error("Error setting archived=%s for %s '%s': %s", archived, kind, name, e)
        return False


def get_archivable_overview(conn: sqlite3.Connection | None) -> dict[str, list[tuple[str, bool, int]]]:
    """Liefert {'users': [(name, archived, event_count)], 'projects': [...]}.

    Grundlage für die Verwaltungs-Sektion in den Einstellungen (Event-Anzahl
    macht sichtbar, wie viele Daten hinter einem Eintrag stehen).
    """
    if not conn:
        return {"users": [], "projects": []}
    out: dict[str, list[tuple[str, bool, int]]] = {"users": [], "projects": []}
    cur = None
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT u.name, u.archived, COUNT(e.id) FROM users u "
            "LEFT JOIN events e ON e.user_id = u.id GROUP BY u.id ORDER BY u.name"
        )
        out["users"] = [(row[0], bool(row[1]), row[2]) for row in cur.fetchall()]
        cur.execute(
            "SELECT p.name, p.archived, COUNT(e.id) FROM projects p "
            "LEFT JOIN events e ON e.project = p.name GROUP BY p.id ORDER BY p.name"
        )
        out["projects"] = [(row[0], bool(row[1]), row[2]) for row in cur.fetchall()]
        return out
    except Error as e:
        logger.error("Error reading archivable overview: %s", e)
        return {"users": [], "projects": []}
    finally:
        if cur is not None:
            cur.close()


def migrate_projects_to_table(conn: sqlite3.Connection | None) -> bool:
    """Migrate existing project names from events into the projects table."""
    if not conn:
        return False
    cur = None
    try:
        cur = conn.cursor()
        cur.execute("SELECT DISTINCT project FROM events")
        for (name,) in cur.fetchall():
            if name:
                check_project(conn, name)
        return True
    except Error as e:
        logger.error("Error migrating projects: %s", e)
        return False
    finally:
        if cur is not None:
            cur.close()


def log_event(
    conn: sqlite3.Connection | None,
    project: str,
    name: str,
    event_type: str,
    timestamp: datetime | None = None,
    date: str | None = None,
) -> bool:
    """Log an event (start/stop) for a session.

    ``date`` ist optional: wird er nicht (oder inkonsistent) angegeben, wird er
    aus ``timestamp`` (bzw. ``datetime.now()``) abgeleitet. Damit ist die
    ``events.date``-Spalte garantiert konsistent zum Zeitstempel — Single
    Source of Truth ist immer der Zeitstempel.
    """
    if not conn or not name or event_type not in ("start", "stop"):
        logger.error("Missing required parameters for log_event.")
        return False
    project = str(project).strip()
    name = str(name).strip()

    cursor = None
    try:
        cursor = conn.cursor()
        user_id = check_user(conn, name)
        if user_id is None:
            return False

        # Ensure project exists in projects table
        check_project(conn, project)

        # Format timestamp (Single Source of Truth)
        ts_obj = timestamp if timestamp else datetime.now()

        # DST-Fold (Uhr um 1 h zurückgestellt): Ein LIVE-Stop (kein expliziter
        # Zeitstempel → datetime.now()), der naiv VOR dem zuletzt geschriebenen
        # (noch offenen) Start liegt, würde beim Paaren zur Waise und die
        # Session bliebe scheinbar ewig offen — die Zeit wäre via
        # close_stale_sessions endgültig weg. Stattdessen auf den Start
        # clampen (Null-Dauer, wie log_break_stop bei negativer Pausendauer).
        # Insertion-Order (id) statt Zeitstempel-Order, weil genau die im
        # Fold-Fall nicht monoton ist. Abstand strikt < 1 h: mehr kann die
        # Zeitumstellung nicht erzeugen (03:00 MESZ existiert als Startzeit
        # nicht). Explizit übergebene Zeitstempel (Editor-Nachtrag, Standby-
        # Stop) werden NIE geclampt: ein zu einem VERGESSENEN Start
        # nachgetragener Stop 13:30 gehört oft gar nicht zum zuletzt offenen
        # Start 14:00 und muss exakt 13:30 bleiben.
        if event_type == "stop" and timestamp is None:
            cursor.execute(
                "SELECT event_type, timestamp FROM events WHERE user_id = ? AND project = ? ORDER BY id DESC LIMIT 1",
                (user_id, project),
            )
            last = cursor.fetchone()
            if last is not None and last[0] == "start":
                last_ts = _parse_ts(last[1])
                if last_ts is not None and ts_obj < last_ts < ts_obj + timedelta(hours=1):
                    logger.warning(
                        "log_event: Stop (%s) liegt vor letztem offenen Start (%s) — "
                        "Zeitumstellung angenommen, Stop auf den Start geclampt.",
                        ts_obj.strftime(TIMESTAMP_FORMAT),
                        last[1],
                    )
                    ts_obj = last_ts

        timestamp_str = ts_obj.strftime(TIMESTAMP_FORMAT)

        # Datum konsequent aus Zeitstempel ableiten. Vom Aufrufer übergebenes
        # ``date`` wird verworfen, wenn es vom Zeitstempel abweicht.
        derived_date = ts_obj.strftime(UI_DATE_FORMAT)
        provided = str(date).strip() if date else ""
        if provided and provided != derived_date:
            logger.warning(
                "log_event: date '%s' weicht vom Zeitstempel ab — verwende '%s'.",
                provided,
                derived_date,
            )
        final_date = derived_date

        # Insert event
        cursor.execute(
            """
            INSERT INTO events (user_id, project, event_type, timestamp, date)
            VALUES (?, ?, ?, ?, ?)
        """,
            (user_id, project, event_type, timestamp_str, final_date),
        )
        conn.commit()

        logger.info(
            "%s logged: user=%s project=%s date=%s ts=%s",
            event_type.capitalize(),
            name,
            project,
            final_date,
            timestamp_str,
        )
        return True
    except Error as e:
        logger.error("Error logging %s event: %s", event_type, e)
        return False
    finally:
        if cursor is not None:
            cursor.close()


def log_start(
    project: str = "1",
    name: str = "Hans",
    timestamp: datetime | None = None,
    date: str | None = None,
    conn: sqlite3.Connection | None = None,
) -> bool:
    """Log the start time of a session."""
    return log_event(conn, project, name, "start", timestamp, date)


def log_stop(
    project: str = "1",
    name: str = "Hans",
    timestamp: datetime | None = None,
    date: str | None = None,
    conn: sqlite3.Connection | None = None,
) -> bool:
    """Log the stop time of a session."""
    return log_event(conn, project, name, "stop", timestamp, date)


def log_break_start(
    project: str,
    name: str,
    break_kind: str,
    is_auto: bool = True,
    source: str = "pomodoro_break",
    started_at: datetime | None = None,
    pomodoro_cycle: int | None = None,
    work_interval_minutes: int | None = None,
    conn: sqlite3.Connection | None = None,
) -> bool:
    """Log the start of a break. Avoids duplicate open breaks for same user/project."""
    if not conn or not project or not name or break_kind not in {"short", "long", "manual"}:
        return False

    cursor = None
    try:
        cursor = conn.cursor()
        user_id = check_user(conn, name)
        if user_id is None:
            return False

        check_project(conn, project)

        cursor.execute(
            """
            SELECT id FROM break_events
            WHERE user_id = ? AND project = ? AND ended_at IS NULL
            ORDER BY started_at DESC
            LIMIT 1
            """,
            (user_id, project),
        )
        if cursor.fetchone() is not None:
            return True

        start_str = (started_at or datetime.now()).strftime(TIMESTAMP_FORMAT)
        cursor.execute(
            """
            INSERT INTO break_events
                (user_id, project, break_kind, started_at, is_auto, source,
                 pomodoro_cycle, work_interval_minutes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                project,
                break_kind,
                start_str,
                1 if is_auto else 0,
                source,
                pomodoro_cycle,
                work_interval_minutes,
            ),
        )
        conn.commit()
        return True
    except Error as e:
        logger.error("Error logging break start: %s", e)
        return False
    finally:
        if cursor:
            cursor.close()


def log_break_stop(
    project: str,
    name: str,
    ended_at: datetime | None = None,
    conn: sqlite3.Connection | None = None,
) -> bool:
    """Close the latest open break for user/project and store duration."""
    if not conn or not project or not name:
        return False

    cursor = None
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM users WHERE name = ?", (name,))
        row = cursor.fetchone()
        if row is None:
            return False
        user_id = row[0]

        cursor.execute(
            """
            SELECT id, started_at
            FROM break_events
            WHERE user_id = ? AND project = ? AND ended_at IS NULL
            ORDER BY started_at DESC
            LIMIT 1
            """,
            (user_id, project),
        )
        open_break = cursor.fetchone()
        if open_break is None:
            return True

        break_id, started_at_str = open_break
        stop_dt = ended_at or datetime.now()
        stop_str = stop_dt.strftime(TIMESTAMP_FORMAT)
        start_dt = datetime.strptime(started_at_str, TIMESTAMP_FORMAT)
        raw_duration = int(elapsed_seconds(start_dt, stop_dt))
        if raw_duration < 0:
            logger.warning(
                "Break #%s: Stop (%s) liegt vor Start (%s) — Dauer auf 0 gesetzt.",
                break_id,
                stop_str,
                started_at_str,
            )
        duration = max(0, raw_duration)

        cursor.execute(
            """
            UPDATE break_events
            SET ended_at = ?, duration_seconds = ?
            WHERE id = ?
            """,
            (stop_str, duration, break_id),
        )
        conn.commit()
        return True
    except (Error, ValueError) as e:
        # ValueError: hand-editierter ``started_at``-Timestamp — darf nicht
        # bis in den Tk-Callback durchschlagen (wie in calculate_duration).
        logger.error("Error logging break stop: %s", e)
        return False
    finally:
        if cursor:
            cursor.close()


def get_open_break(project: str, name: str, conn: sqlite3.Connection | None = None) -> dict | None:
    """Return the currently open break for user/project if present."""
    if not conn or not project or not name:
        return None
    cursor = None
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM users WHERE name = ?", (name,))
        row = cursor.fetchone()
        if row is None:
            return None
        user_id = row[0]
        cursor.execute(
            """
            SELECT id, break_kind, started_at, is_auto, source
            FROM break_events
            WHERE user_id = ? AND project = ? AND ended_at IS NULL
            ORDER BY started_at DESC
            LIMIT 1
            """,
            (user_id, project),
        )
        r = cursor.fetchone()
        if r is None:
            return None
        return {
            "id": r[0],
            "break_kind": r[1],
            "started_at": r[2],
            "is_auto": bool(r[3]),
            "source": r[4],
        }
    except Error as e:
        logger.error("Error reading open break: %s", e)
        return None
    finally:
        if cursor:
            cursor.close()


def close_stale_breaks(conn: sqlite3.Connection | None = None) -> int:
    """Close all open breaks left over from a previous session (e.g. after crash).

    Verwaiste Pausen werden mit ``ended_at = started_at`` und Dauer 0
    geschlossen (Spiegel von ``close_stale_sessions``): die Wanduhr-Zeit über
    einen Crash/Neustart hinweg ist keine Pause und würde die Pausenstatistik
    sonst um Stunden/Tage verfälschen.
    """
    if not conn:
        return 0
    cursor = None
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT id, started_at FROM break_events WHERE ended_at IS NULL")
        stale = cursor.fetchall()
        if not stale:
            return 0
        now_str = datetime.now().strftime(TIMESTAMP_FORMAT)
        for break_id, started_at_str in stale:
            ended_at = started_at_str if started_at_str else now_str
            cursor.execute(
                "UPDATE break_events SET ended_at = ?, duration_seconds = 0 WHERE id = ?",
                (ended_at, break_id),
            )
        conn.commit()
        logger.info("Closed %d stale open break(s) from previous session (duration 0).", len(stale))
        return len(stale)
    except Error as e:
        logger.warning("Error closing stale breaks: %s", e)
        return 0
    finally:
        if cursor:
            cursor.close()


def pair_sessions_lifo(events):
    """Paart ``(event_type, datetime)``-Events per **LIFO-Stack** zu Sessions.

    ``events``: Iterable von ``(event_type, datetime)`` (gleiche (user, project)-
    Gruppe). Wird stabil nach ``(Zeitstempel, Start-vor-Stop)`` sortiert; jeder
    Stop bindet den **jüngsten** offenen Start (``stack.pop()``).

    Warum LIFO statt FIFO für Dauer-Berechnungen: Die Dauer-Funktionen scannen
    ALLE Events eines Projekts über alle Tage. Ein vergessener/verwaister Start
    (kein Stopp) bleibt mit LIFO am Boden des Stacks liegen und wird nie von
    einem viel späteren Stopp einer anderen Session „eingefangen". Damit gibt es
    keine tagübergreifenden Mega-Paare mehr (die sonst bis zu 24h auf
    Zwischentage warfen) und die Paarung verschiebt sich nicht. Echte
    Mitternachts-Sessions bleiben korrekt gepaart (jüngster offener Start bindet
    den Folgetag-Stopp).

    Tiebreak bei identischem Zeitstempel: In einer Gleich-Timestamp-Gruppe
    binden Stops zuerst offene Starts aus FRÜHEREN Zeitstempeln. Sonst
    entstünde bei Rücken-an-Rücken-Sessions (Stop A == Start B) ein
    Null-Dauer-Paar plus Mega-Session — im Widerspruch zur FIFO-Tagesliste
    (``_pair_day_sessions``), die für dieselben Daten zwei normale Sessions
    zeigt. Erst wenn kein älterer offener Start existiert, bindet ein Stop
    einen gleichzeitigen Start (bewusstes Null-Dauer-Paar statt zweier Waisen).

    Yields ``(start_dt, stop_dt)``: ``stop_dt=None`` für offene/verwaiste Starts,
    ``start_dt=None`` für verwaiste Stops.
    """
    ordered = sorted(events, key=lambda e: e[1])
    stack: list = []
    for _ts, group in groupby(ordered, key=lambda e: e[1]):
        starts: list = []
        deferred_stops: list = []
        for etype, ts in group:
            if etype == "start":
                starts.append(ts)
            elif etype == "stop":
                if stack:
                    yield stack.pop(), ts
                else:
                    deferred_stops.append(ts)
        stack.extend(starts)
        for ts in deferred_stops:
            if stack:
                yield stack.pop(), ts
            else:
                yield None, ts
    for ts in stack:  # übrig gebliebene (verwaiste) Starts
        yield ts, None


def merge_intervals_seconds(intervals) -> float:
    """Summiert die **Vereinigung** von ``(start_dt, stop_dt)``-Intervallen (s).

    Überlappende Intervalle werden zusammengeführt, statt ihre Längen zu
    addieren — so zählt überlappende Zeit nie doppelt, und die Vereinigung von
    Intervallen, die in ein Tagesfenster geschnitten wurden, kann strukturell
    nie über die Tageslänge liegen. Gezählt wird echt vergangene Zeit
    (``elapsed_seconds``): Umstellungstage haben 23 bzw. 25 h.
    """
    ivs = sorted(iv for iv in intervals if iv[0] is not None and iv[1] is not None and iv[1] > iv[0])
    if not ivs:
        return 0.0
    total = 0.0
    cur_start, cur_end = ivs[0]
    for s, e in ivs[1:]:
        if s <= cur_end:
            if e > cur_end:
                cur_end = e
        else:
            total += elapsed_seconds(cur_start, cur_end)
            cur_start, cur_end = s, e
    total += elapsed_seconds(cur_start, cur_end)
    return total


def calculate_duration(project: str = "1", name: str = "Hans", conn: sqlite3.Connection | None = None) -> float:
    """Calculate the total duration of a session across all days."""
    if not conn or not name:
        logger.debug("Connection and name are required.")
        return 0

    cursor = None
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM users WHERE name = ?", (name,))
        row = cursor.fetchone()
        if row is None:
            return 0
        user_id = row[0]
        cursor.execute(
            """
            SELECT event_type, timestamp
            FROM events
            WHERE project = ? AND user_id = ?
            ORDER BY timestamp
        """,
            (project, user_id),
        )

        events = cursor.fetchall()
        parsed = []
        for event_type, timestamp_str in events:
            try:
                parsed.append((event_type, datetime.strptime(timestamp_str, TIMESTAMP_FORMAT)))
            except ValueError:
                continue

        # LIFO-Paarung (robust gegen verwaiste Starts) + Vereinigung der
        # Intervalle (überlappende Sessions zählen nicht doppelt).
        return merge_intervals_seconds(pair_sessions_lifo(parsed))
    except (Error, ValueError) as e:
        logger.error("Error calculating duration: %s", e)
        return 0
    finally:
        if cursor is not None:
            cursor.close()


def calculate_daily_duration(
    project: str = "1",
    name: str = "Hans",
    date: str | None = None,
    conn: sqlite3.Connection | None = None,
) -> float:
    """Calculate the duration for a single day only.

    Sessions, die Mitternacht überspannen, werden anteilig auf beide Tage
    verteilt — d. h. eine Session 23:50 → 00:30 trägt 10 min zum Vortag
    und 30 min zum Folgetag bei.
    """
    if not conn or not name:
        return 0
    if date is None:
        date = datetime.now().strftime("%d-%m-%Y")

    try:
        target_day = datetime.strptime(date, "%d-%m-%Y").date()
    except ValueError:
        return 0

    cursor = None
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM users WHERE name = ?", (name,))
        row = cursor.fetchone()
        if row is None:
            return 0
        user_id = row[0]
        # Events für (user, project) im Timestamp-Fenster ±1 Tag laden und
        # start/stop paaren. Der Rand deckt Sessions ab, deren Start- bzw.
        # Stop-Event auf den Nachbartag fällt (Mitternachts-Split); Begründung
        # und Paarungs-Invarianten siehe _timestamp_window.
        ts_lo, ts_hi = _timestamp_window(target_day, target_day)
        cursor.execute(
            """
            SELECT event_type, timestamp
            FROM events
            WHERE project = ? AND user_id = ? AND timestamp >= ? AND timestamp < ?
            ORDER BY timestamp
        """,
            (project, user_id, ts_lo, ts_hi),
        )

        events = cursor.fetchall()
        from datetime import timedelta as _td

        parsed = []
        for event_type, timestamp_str in events:
            ts = _parse_ts(timestamp_str)
            if ts is not None:
                parsed.append((event_type, ts))

        day_start = datetime.combine(target_day, datetime.min.time())
        day_end = day_start + _td(days=1)
        # Auf den Tag zugeschnittene Intervalle sammeln und als Vereinigung
        # summieren: kein Doppelzählen bei Überschneidung, struktureller 24h-
        # Deckel, und LIFO verhindert tagübergreifende Mega-Paare.
        day_intervals = []
        for start_time, stop_time in pair_sessions_lifo(parsed):
            if start_time is None or stop_time is None:
                continue
            chunk_start = max(start_time, day_start)
            chunk_end = min(stop_time, day_end)
            if chunk_end > chunk_start:
                day_intervals.append((chunk_start, chunk_end))

        return merge_intervals_seconds(day_intervals)
    except Error as e:
        logger.error("Error calculating daily duration: %s", e)
        return 0
    finally:
        if cursor is not None:
            cursor.close()


# Rand des Timestamp-Fensters: deckt Sessions ab, die bis zu N Mitternächte
# überspannen (z. B. übers Wochenende laufen gelassen, App nie neu gestartet).
_WINDOW_MARGIN_DAYS = 3


def _timestamp_window(first_day, last_day) -> tuple[str, str]:
    """Timestamp-Grenzen ``[lo, hi)`` für Dauer-Berechnungen über ``first_day..last_day``.

    Der Rand von ``_WINDOW_MARGIN_DAYS`` Tagen stellt sicher, dass Start UND
    Stop einer Session, die in die Fenstertage hineinragt, mitgelesen werden —
    auch wenn sie mehrere Mitternächte überspannt (z. B. Fr 22:00 → So 01:00
    bei durchgehend laufender App). Noch längere Sessions entstehen im
    Normalbetrieb nicht: der Idle-Monitor stoppt verwaiste Sessions und
    ``close_stale_sessions`` räumt bei jedem App-Start auf; eine Session über
    mehr als ``_WINDOW_MARGIN_DAYS`` Mitternächte würde an den Fensterrändern
    beschnitten (bewusste, dokumentierte Grenze).

    Die LIFO-Paarung bleibt im Fenster identisch zur Voll-Historie: verwaiste
    Starts außerhalb lägen ohnehin am Stack-Boden und würden nie von einem
    Stop im Fenster gebunden; ein verwaister Stop im Fenster wird ohne seinen
    (uralten) Start zu ``(None, ts)`` und verworfen — das verhindert
    Phantom-Paare über Wochen hinweg (bewusste Verbesserung).

    ``TIMESTAMP_FORMAT`` (``YYYY-MM-DD HH:MM:SS``) ist lexikografisch sortier-
    bar, daher funktioniert der String-Vergleich in SQL direkt und nutzt
    ``idx_events_user_ts``. Die ``date``-Spalte (``DD-MM-YYYY``) ist dafür
    ungeeignet.
    """
    lo = datetime.combine(first_day - timedelta(days=_WINDOW_MARGIN_DAYS), datetime.min.time())
    hi = datetime.combine(last_day + timedelta(days=_WINDOW_MARGIN_DAYS + 1), datetime.min.time())
    return lo.strftime(TIMESTAMP_FORMAT), hi.strftime(TIMESTAMP_FORMAT)


def fetch_day_events(
    conn: sqlite3.Connection | None,
    ts_lo: str,
    ts_hi: str,
    user: str | None = None,
    project: str | None = None,
    limit: int | None = None,
) -> list[tuple]:
    """Lädt Events eines Timestamp-Fensters ``[ts_lo, ts_hi)`` für die Anzeige.

    Liefert Zeilen ``(id, user, project, event_type, timestamp)`` chronologisch
    — exakt das Format, das die FIFO-Paarung (``_pair_day_sessions`` in der
    App) erwartet. ``user``/``project`` filtern optional; ``limit`` deckelt
    entartete Datenbestände.

    WICHTIG (Paarungs-Invariante): Alle Anzeige-Pfade (Tagesliste in
    day_list.DayListView,
    Doppel-Stop-Guard und Überschneidungs-Prüfung des Session-Editors) müssen
    ihre Events über diese Funktion laden — nur wenn alle Pfade dieselbe
    Event-Menge sehen, paaren sie identisch.
    """
    if conn is None:
        return []
    sql = (
        "SELECT e.id, u.name, e.project, e.event_type, e.timestamp "
        "FROM events e JOIN users u ON u.id = e.user_id "
        "WHERE e.timestamp >= ? AND e.timestamp < ?"
    )
    params: list = [ts_lo, ts_hi]
    if user is not None:
        sql += " AND u.name = ?"
        params.append(user)
    if project is not None:
        sql += " AND e.project = ?"
        params.append(project)
    sql += " ORDER BY e.timestamp"
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    cursor = conn.cursor()
    cursor.execute(sql, tuple(params))
    return cursor.fetchall()


def _parse_ts(timestamp_str: str) -> datetime | None:
    """Parst einen DB-Timestamp; ``None`` bei ungültigem Format.

    ``fromisoformat`` ist ~10× schneller als ``strptime`` und akzeptiert das
    gespeicherte Format ``YYYY-MM-DD HH:MM:SS`` direkt. Timezone-behaftete
    Werte (z. B. aus hand-editierten DBs) werden wie früher bei ``strptime``
    verworfen — ein einzelner aware-Timestamp würde sonst beim Sortieren
    gegen naive Timestamps mit ``TypeError`` crashen.
    """
    try:
        ts = datetime.fromisoformat(timestamp_str)
    except (ValueError, TypeError):
        return None
    return None if ts.tzinfo is not None else ts


def _resolve_user_id(conn, name) -> int | None:
    """Liefert die user_id zum Namen oder ``None`` (mit Fehler-Logging)."""
    cursor = None
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM users WHERE name = ?", (name,))
        row = cursor.fetchone()
        return row[0] if row else None
    except Error as e:
        logger.error("Error resolving user id: %s", e)
        return None
    finally:
        if cursor is not None:
            cursor.close()


def _hours_by_project_day(conn, user_id, days, project_filter=None) -> dict[str, dict[str, float]]:
    """Verteilt abgeschlossene Sessions sekundengenau auf ``days`` je Projekt.

    Ein **einziger**, per Timestamp-Fenster begrenzter Scan über die Events des
    Nutzers (optional auf ein Projekt gefiltert; Fenster-Rationale siehe
    :func:`_timestamp_window`). Start/Stop werden je Projekt gepaart; jede
    Session wird anteilig auf die Ziel-Tage verteilt (Mitternachts-Split),
    identisch zur Semantik von :func:`calculate_daily_duration`.

    Rückgabe: ``{YYYY-MM-DD: {project: seconds}}`` (nur belegte Einträge).
    """
    day_bounds = [
        (
            d.strftime("%Y-%m-%d"),
            datetime.combine(d, datetime.min.time()),
            datetime.combine(d, datetime.min.time()) + timedelta(days=1),
        )
        for d in days
    ]
    out: dict[str, dict[str, float]] = {iso: {} for iso, _, _ in day_bounds}

    # Timestamp-Fenster ±1 Tag um die angefragten Tage — deckt Mitternachts-
    # Sessions an den Fensterrändern ab; Begründung siehe _timestamp_window.
    ts_lo, ts_hi = _timestamp_window(min(days), max(days))

    cursor = None
    try:
        cursor = conn.cursor()
        if project_filter is not None:
            cursor.execute(
                "SELECT project, event_type, timestamp FROM events"
                " WHERE user_id = ? AND project = ? AND timestamp >= ? AND timestamp < ?"
                " ORDER BY project, timestamp",
                (user_id, project_filter, ts_lo, ts_hi),
            )
        else:
            cursor.execute(
                "SELECT project, event_type, timestamp FROM events"
                " WHERE user_id = ? AND timestamp >= ? AND timestamp < ?"
                " ORDER BY project, timestamp",
                (user_id, ts_lo, ts_hi),
            )
        rows = cursor.fetchall()
    except Error as e:
        logger.error("Error reading events for week view: %s", e)
        return out
    finally:
        if cursor is not None:
            cursor.close()

    # Events je Projekt sammeln und mit derselben LIFO-Paarung wie die übrigen
    # Dauer-Berechnungen (calculate_duration/calculate_daily_duration) auswerten.
    # Hinweis: Die Tagesliste (day_list.py; Paarung: _pair_day_sessions in der
    # App) paart bewusst FIFO —
    # dort geht es um die Anzeige einzelner Sessions in Erfassungsreihenfolge;
    # für SUMMEN ist LIFO robuster (verwaiste Starts bilden keine Mega-Paare,
    # siehe pair_sessions_lifo-Docstring). Beide liefern für saubere Daten
    # identische Ergebnisse.
    events_by_project: dict[str, list] = {}
    for project, event_type, ts_str in rows:
        ts = _parse_ts(ts_str)
        if ts is not None:
            events_by_project.setdefault(project, []).append((event_type, ts))

    # Zugeschnittene Intervalle je (Tag, Projekt) sammeln, dann als Vereinigung
    # summieren (LIFO-Paarung + Union → robust gegen Waisen, kein Doppelzählen,
    # max. 24h/Tag).
    # Nur die Tage durchlaufen, die eine Session tatsächlich berührt (statt
    # Sessions × alle Tage) — hält lange Zeiträume (Gleitzeit seit Monaten)
    # linear in der Session-Anzahl.
    bounds_by_day = {start.date(): (iso, start, end) for iso, start, end in day_bounds}
    day_proj_intervals: dict[tuple, list] = {}
    for project, evs in events_by_project.items():
        for start_time, stop_time in pair_sessions_lifo(evs):
            if start_time is None or stop_time is None:
                continue
            day = start_time.date()
            while day <= stop_time.date():
                bounds = bounds_by_day.get(day)
                day += timedelta(days=1)
                if bounds is None:
                    continue
                iso, day_start, day_end = bounds
                chunk_start = max(start_time, day_start)
                chunk_end = min(stop_time, day_end)
                if chunk_end > chunk_start:
                    day_proj_intervals.setdefault((iso, project), []).append((chunk_start, chunk_end))

    for (iso, project), ivs in day_proj_intervals.items():
        out[iso][project] = merge_intervals_seconds(ivs)
    return out


def compute_last_n_days_hours(
    conn: sqlite3.Connection | None,
    name: str,
    project: str,
    n: int = 7,
    end_date=None,
) -> list[tuple[str, float]]:
    """Berechnet die Arbeitsstunden pro Tag für ``n`` Tage bis ``end_date`` (inkl.).

    Liefert eine Liste der Länge ``n`` mit ``(YYYY-MM-DD, hours)`` — Tage ohne
    Einträge erhalten ``0.0``. Sessions über Mitternacht werden anteilig verbucht.
    Ein einziger DB-Scan (siehe :func:`_hours_by_project_day`).

    ``end_date`` ist ein ``date``-Objekt; Default = heute.
    """
    if not conn or not name or not project or n <= 0:
        return []

    user_id = _resolve_user_id(conn, name)
    last_day = end_date if end_date is not None else datetime.now().date()
    days = [last_day - timedelta(days=off) for off in range(n - 1, -1, -1)]
    if user_id is None:
        return [(d.strftime("%Y-%m-%d"), 0.0) for d in days]

    by_day = _hours_by_project_day(conn, user_id, days, project_filter=project)
    result: list[tuple[str, float]] = []
    for d in days:
        iso = d.strftime("%Y-%m-%d")
        result.append((iso, by_day.get(iso, {}).get(project, 0.0) / 3600.0))
    return result


def compute_last_n_days_hours_by_project(
    conn: sqlite3.Connection | None,
    name: str,
    n: int = 7,
    end_date=None,
) -> list[tuple[str, dict[str, float]]]:
    """Wie :func:`compute_last_n_days_hours`, aber **alle Projekte** des Nutzers.

    Liefert eine Liste der Länge ``n`` mit ``(YYYY-MM-DD, {project: hours})`` —
    nur Projekte mit Stunden > 0 erscheinen im Tages-Dict. Ein einziger DB-Scan.
    """
    if not conn or not name or n <= 0:
        return []

    last_day = end_date if end_date is not None else datetime.now().date()
    days = [last_day - timedelta(days=off) for off in range(n - 1, -1, -1)]
    user_id = _resolve_user_id(conn, name)
    if user_id is None:
        return [(d.strftime("%Y-%m-%d"), {}) for d in days]

    by_day = _hours_by_project_day(conn, user_id, days)
    result: list[tuple[str, dict[str, float]]] = []
    for d in days:
        iso = d.strftime("%Y-%m-%d")
        hours = {proj: secs / 3600.0 for proj, secs in by_day.get(iso, {}).items() if secs > 0}
        result.append((iso, hours))
    return result


def close_stale_sessions(conn: sqlite3.Connection | None) -> int:
    """Schließt verwaiste Start-Events ohne passenden Stopp (z. B. nach Absturz).

    Paart je (user, project) per LIFO-Stack über alle Events und schließt JEDEN
    übrig gebliebenen offenen Start. Liegt ein ``last_seen``-Heartbeat (siehe
    ``write_heartbeat``) NACH dem Start, endet die Session dort — dem letzten
    Lebenszeichen des unsauber beendeten Laufs — statt mit einem
    Null-Dauer-Stopp am Start-Zeitstempel selbst (Fallback ohne bzw. mit
    älterem Heartbeat, ebenso bei Alt-DBs ohne ``app_state``-Tabelle).
    Der Heartbeat wird dabei verbraucht (``clear_heartbeat``).

    Im Gegensatz zur früheren ``NOT EXISTS (späterer Stopp)``-Prüfung
    erkennt das auch *verschachtelte Doppel-Starts* (start, start, stop, stop),
    bei denen ein Start unpaarig bleibt, obwohl es einen späteren Stopp gibt.
    Idempotent: ist alles gepaart, passiert nichts. Gibt die Anzahl geschlossener
    Sessions zurück.
    """
    if not conn:
        return 0
    closed = 0
    heartbeat = read_heartbeat(conn)
    # Timestamp- und Datums-String zusammen ableiten: entweder beide oder keiner
    # (macht die Kopplung auch für den Typchecker sichtbar).
    hb_strs = (heartbeat.strftime(TIMESTAMP_FORMAT), heartbeat.strftime(UI_DATE_FORMAT)) if heartbeat else None
    try:
        from collections import defaultdict

        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, user_id, project, event_type, timestamp, date FROM events ORDER BY user_id, project, timestamp"
        )
        groups: dict[tuple, list] = defaultdict(list)
        for eid, uid, project, etype, ts_str, date_str in cursor.fetchall():
            groups[(uid, project)].append((eid, etype, ts_str, date_str))

        leftover_starts = []  # (user_id, project, ts_str, date_str)
        for (uid, project), evs in groups.items():
            # Zeitstempel-String ist ISO-sortierbar; id als Tiebreak macht die
            # Reihenfolge deterministisch. Gleicher Tiebreak wie in
            # pair_sessions_lifo: In einer Gleich-Timestamp-Gruppe binden Stops
            # zuerst offene Starts aus FRÜHEREN Zeitstempeln — sonst bliebe bei
            # „Stop A == Start B" der falsche (ältere) Start übrig und würde
            # hier geschlossen, obwohl die jüngere Session die offene ist.
            evs.sort(key=lambda r: (r[2], r[0]))
            stack = []
            for _ts_str, grp in groupby(evs, key=lambda r: r[2]):
                starts = []
                deferred_stops = 0
                for _eid, etype, ts_str, date_str in grp:
                    if etype == "start":
                        starts.append((ts_str, date_str))
                    elif etype == "stop":
                        # Stop bindet den jüngsten ÄLTEREN offenen Start.
                        if stack:
                            stack.pop()
                        else:
                            deferred_stops += 1
                stack.extend(starts)
                # Übrige Stops binden gleichzeitige Starts (Null-Dauer-Paar);
                # verwaister Stop ohne jeden Start wird ignoriert.
                for _ in range(deferred_stops):
                    if stack:
                        stack.pop()
            for ts_str, date_str in stack:
                leftover_starts.append((uid, project, ts_str, date_str))

        for uid, project, ts_str, date_str in leftover_starts:
            # Zeitstempel-Strings sind ISO-sortierbar: Heartbeat nur verwenden,
            # wenn er NACH dem Start liegt (sonst Null-Dauer wie bisher).
            if hb_strs is not None and hb_strs[0] > ts_str:
                stop_ts, stop_date = hb_strs
            else:
                stop_ts, stop_date = ts_str, date_str
            cursor.execute(
                "INSERT INTO events (user_id, project, event_type, timestamp, date) VALUES (?, ?, 'stop', ?, ?)",
                (uid, project, stop_ts, stop_date),
            )
            closed += 1
            logger.info(
                "Closed stale session: open start at %s -> stop at %s (user_id=%s, project=%s)",
                ts_str,
                stop_ts,
                uid,
                project,
            )
        if closed:
            conn.commit()
        if heartbeat is not None:
            clear_heartbeat(conn)
    except Error as e:
        logger.error("Error closing stale sessions: %s", e)
    return closed


def calculate_daily_break_duration(
    name: str = "Hans",
    date: str | None = None,
    conn: sqlite3.Connection | None = None,
) -> float:
    """Sum completed break durations for a user on a given day (all projects)."""
    if not conn or not name:
        return 0
    if date is None:
        date = datetime.now().strftime("%d-%m-%Y")
    # break_events.started_at is stored as YYYY-MM-DD HH:MM:SS. Use a half-open
    # range [day 00:00:00, next day 00:00:00) instead of LIKE so the index on
    # (user_id, started_at) is used reliably.
    try:
        from datetime import timedelta as _td

        day = datetime.strptime(date, "%d-%m-%Y").date()
    except ValueError:
        return 0
    lower = datetime.combine(day, datetime.min.time()).strftime(TIMESTAMP_FORMAT)
    upper = datetime.combine(day + _td(days=1), datetime.min.time()).strftime(TIMESTAMP_FORMAT)

    cursor = None
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM users WHERE name = ?", (name,))
        row = cursor.fetchone()
        if row is None:
            return 0
        user_id = row[0]
        cursor.execute(
            """
            SELECT COALESCE(SUM(duration_seconds), 0)
            FROM break_events
            WHERE user_id = ?
              AND started_at >= ?
              AND started_at < ?
              AND duration_seconds IS NOT NULL
        """,
            (user_id, lower, upper),
        )
        total = cursor.fetchone()[0]
        return float(total)
    except Error as e:
        logger.error("Error calculating daily break duration: %s", e)
        return 0
    finally:
        if cursor is not None:
            cursor.close()


def get_event_by_id(conn: sqlite3.Connection | None, event_id: int) -> dict | None:
    """Return a single event as dict, or None if not found."""
    if not conn:
        return None
    cur = None
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT e.id, u.name, e.project, e.event_type, e.timestamp, e.date
            FROM events e
            JOIN users u ON u.id = e.user_id
            WHERE e.id = ?
        """,
            (event_id,),
        )
        row = cur.fetchone()
        if row is None:
            return None
        return {
            "id": row[0],
            "user": row[1],
            "project": row[2],
            "event_type": row[3],
            "timestamp": row[4],
            "date": row[5],
        }
    except Error as e:
        logger.error("Error fetching event %s: %s", event_id, e)
        return None
    finally:
        if cur is not None:
            cur.close()


def update_event(
    conn: sqlite3.Connection | None,
    event_id: int,
    project: str,
    timestamp: str,
    date: str | None = None,
) -> bool:
    """Update project, timestamp und (abgeleitetes) date eines Events.

    ``date`` wird IMMER aus ``timestamp`` abgeleitet — ein abweichend
    übergebener Wert führt zu einer Warnung und wird ignoriert. Damit kann
    die UI den Zeitstempel ändern, ohne dass die Tag-Zuordnung veraltet.
    """
    if not conn:
        return False
    cur = None
    try:
        # Validate timestamp format and derive date.
        parsed_ts = datetime.strptime(timestamp, TIMESTAMP_FORMAT)
        derived_date = parsed_ts.strftime(UI_DATE_FORMAT)
        if date and str(date).strip() and str(date).strip() != derived_date:
            logger.warning(
                "update_event(%s): date '%s' weicht vom Zeitstempel ab — verwende '%s'.",
                event_id,
                date,
                derived_date,
            )
        final_date = derived_date

        # Projekt-Auflösung VOR der Transaktion: ``check_project`` committet
        # für sich — mitten im ``with conn``-Block würde das die Atomarität
        # des UPDATE brechen (Muster wie in log_event).
        check_project(conn, project)

        with conn:
            cur = conn.cursor()
            cur.execute(
                """
                UPDATE events SET project = ?, timestamp = ?, date = ?
                WHERE id = ?
            """,
                (project, timestamp, final_date, event_id),
            )
        logger.info(
            "Event %s updated: project=%s, timestamp=%s, date=%s",
            event_id,
            project,
            timestamp,
            final_date,
        )
        return cur.rowcount > 0
    except (Error, ValueError) as e:
        logger.error("Error updating event %s: %s", event_id, e)
        return False
    finally:
        if cur:
            cur.close()


def validate_event_pair(conn: sqlite3.Connection | None, event_id: int) -> tuple[bool, str]:
    """Prüft Plausibilität eines Events ggü. seinem Pendant (start↔stop).

    Liefert ``(ok, message)``. ``ok=False`` bedeutet, dass die zeitliche
    Reihenfolge verletzt ist (Stop vor Start oder Start nach Stop des Paares).
    Findet sich kein passendes Pendant, gilt der Eintrag als zulässig
    (z. B. offene Session ohne Stop).
    """
    if not conn:
        return False, "Keine Datenbankverbindung."
    ev = get_event_by_id(conn, event_id)
    if ev is None:
        return False, "Eintrag nicht gefunden."
    try:
        ts = datetime.strptime(ev["timestamp"], TIMESTAMP_FORMAT)
    except ValueError:
        return False, f"Ungültiger Zeitstempel: {ev['timestamp']}"

    cur = conn.cursor()
    try:
        if ev["event_type"] == "stop":
            # Suche das zuletzt eingefügte Start-Event desselben (User, Projekt)
            # vor diesem Stop. Wir orientieren uns an ``id`` (Insertion Order),
            # damit auch Pairs erkannt werden, deren Reihenfolge durch eine
            # Bearbeitung verkehrt wurde (Stop-vor-Start temporär) — eine reine
            # Zeitstempel-Order würde genau diesen Negativ-Dauer-Fall übersehen.
            cur.execute(
                """
                SELECT e.timestamp FROM events e
                JOIN users u ON u.id = e.user_id
                WHERE u.name = ? AND e.project = ? AND e.event_type = 'start'
                  AND e.id < ?
                ORDER BY e.id DESC LIMIT 1
                """,
                (ev["user"], ev["project"], event_id),
            )
            row = cur.fetchone()
            if row is None:
                return True, "Kein zugehöriger Start gefunden — geprüft."
            try:
                start_ts = datetime.strptime(row[0], TIMESTAMP_FORMAT)
            except ValueError:
                return True, ""
            if ts < start_ts:
                return False, f"Stop ({ts}) liegt vor zugehörigem Start ({start_ts})."
            return True, ""
        else:  # start
            # Nachfolgender Stop desselben (User, Projekt) per Insertion Order.
            cur.execute(
                """
                SELECT e.timestamp FROM events e
                JOIN users u ON u.id = e.user_id
                WHERE u.name = ? AND e.project = ? AND e.event_type = 'stop'
                  AND e.id > ?
                ORDER BY e.id ASC LIMIT 1
                """,
                (ev["user"], ev["project"], event_id),
            )
            row = cur.fetchone()
            if row is None:
                return True, "Kein zugehöriger Stop gefunden — offene Session."
            try:
                stop_ts = datetime.strptime(row[0], TIMESTAMP_FORMAT)
            except ValueError:
                return True, ""
            if ts > stop_ts:
                return False, f"Start ({ts}) liegt nach zugehörigem Stop ({stop_ts})."
            return True, ""
    finally:
        cur.close()


def migrate_repair_dates(conn: sqlite3.Connection | None) -> int:
    """Repariert ``events.date``-Werte, die vom Zeitstempel abweichen.

    Wird einmalig pro Datenbank ausgeführt (Marker in ``migration_log``).
    Gibt die Anzahl reparierter Zeilen zurück.
    """
    if not conn:
        return 0
    marker = "repair_dates_v1"
    try:
        cur = conn.cursor()
        cur.execute(
            """CREATE TABLE IF NOT EXISTS migration_log (
                table_name TEXT PRIMARY KEY,
                migrated_at DATETIME NOT NULL
            )"""
        )
        cur.execute("SELECT 1 FROM migration_log WHERE table_name = ?", (marker,))
        if cur.fetchone() is not None:
            return 0
        # In der DB ist ``timestamp`` als ``YYYY-MM-DD HH:MM:SS`` gespeichert,
        # ``date`` als ``DD-MM-YYYY``. Berechne erwarteten Wert per substr().
        derived_expr = "substr(timestamp,9,2) || '-' || substr(timestamp,6,2) || '-' || substr(timestamp,1,4)"
        with conn:
            cur.execute(f"UPDATE events SET date = {derived_expr} WHERE date IS NULL OR date != {derived_expr}")
            repaired = cur.rowcount
            cur.execute(
                "INSERT INTO migration_log (table_name, migrated_at) VALUES (?, ?)",
                (marker, datetime.now().strftime(TIMESTAMP_FORMAT)),
            )
        if repaired:
            logger.info("migrate_repair_dates: %d Zeilen repariert.", repaired)
        return repaired
    except Error as e:
        logger.error("migrate_repair_dates fehlgeschlagen: %s", e)
        return 0


def delete_event(conn: sqlite3.Connection | None, event_id: int) -> bool:
    """Delete a single event by ID."""
    if not conn:
        return False
    cur = None
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM events WHERE id = ?", (event_id,))
        conn.commit()
        logger.info("Event %s deleted.", event_id)
        return cur.rowcount > 0
    except Error as e:
        logger.error("Error deleting event %s: %s", event_id, e)
        return False
    finally:
        if cur is not None:
            cur.close()


def delete_session(
    conn: sqlite3.Connection | None,
    start_id: int | None,
    stop_id: int | None,
) -> bool:
    """Lösche Start- und Stop-Event einer Session **atomar**.

    Beide IDs werden in einer Transaktion entfernt — schlägt eine teilweise
    fehl, wird alles zurückgerollt, damit kein verwaister Halb-Eintrag (Start
    ohne Stop o. ä.) zurückbleibt. ``None``-IDs werden übersprungen. Liefert
    ``True``, wenn mindestens ein Event gelöscht wurde.
    """
    if not conn:
        return False
    ids = [i for i in (start_id, stop_id) if i is not None]
    if not ids:
        return False
    try:
        with conn:
            cur = conn.cursor()
            deleted = 0
            for eid in ids:
                cur.execute("DELETE FROM events WHERE id = ?", (eid,))
                deleted += cur.rowcount
        logger.info("Session deleted: events %s (%d rows).", ids, deleted)
        return deleted > 0
    except Error as e:
        logger.error("Error deleting session %s: %s", ids, e)
        return False


# ---------------------------------------------------------------------------
# Undo, Projekt-Umbenennung, Notiz-Vorschläge
# ---------------------------------------------------------------------------


def fetch_events_by_ids(conn: sqlite3.Connection | None, ids: list[int]) -> list[dict]:
    """Liefert die vollständigen Event-Zeilen (für ein späteres Undo) zu ``ids``."""
    ids = [i for i in ids if i is not None]
    if not conn or not ids:
        return []
    cur = None
    try:
        cur = conn.cursor()
        marks = ",".join("?" * len(ids))
        cur.execute(
            f"SELECT id, user_id, project, event_type, timestamp, date FROM events WHERE id IN ({marks})",
            ids,
        )
        cols = ("id", "user_id", "project", "event_type", "timestamp", "date")
        return [dict(zip(cols, row, strict=True)) for row in cur.fetchall()]
    except Error as e:
        logger.error("Error fetching events %s: %s", ids, e)
        return []
    finally:
        if cur is not None:
            cur.close()


def restore_events(conn: sqlite3.Connection | None, rows: list[dict]) -> bool:
    """Stellt per ``fetch_events_by_ids`` gesicherte Events wieder her (Undo).

    Die Original-IDs werden wiederverwendet — ``AUTOINCREMENT`` vergibt
    gelöschte IDs nie neu, eine Kollision ist daher ausgeschlossen. Atomar:
    entweder alle oder keines.
    """
    if not conn or not rows:
        return False
    try:
        with conn:
            conn.executemany(
                "INSERT INTO events (id, user_id, project, event_type, timestamp, date) "
                "VALUES (:id, :user_id, :project, :event_type, :timestamp, :date)",
                rows,
            )
        logger.info("Events restored: %s", [r["id"] for r in rows])
        return True
    except Error as e:
        logger.error("Error restoring events: %s", e)
        return False


def _merge_note_text(a: str, b: str) -> str:
    a, b = (a or "").strip(), (b or "").strip()
    if not a or a == b:
        return b
    if not b:
        return a
    return f"{a}\n{b}"


def rename_project(conn: sqlite3.Connection | None, old: str, new: str) -> tuple[bool, str]:
    """Benennt ein Projekt um — inkl. aller Events, Pausen und Tagesnotizen.

    Existiert ``new`` bereits, werden beide Projekte **zusammengeführt**:
    Events/Pausen wandern zu ``new``; kollidierende Tagesnotizen (gleicher
    Benutzer + Tag) werden zeilenweise verbunden, der Übertragen-Status
    bleibt nur gesetzt, wenn beide Seiten übertragen waren. Alles in einer
    Transaktion. Rückgabe: (ok, "renamed" | "merged" | Fehlertext).
    """
    old, new = (old or "").strip(), (new or "").strip()
    if not conn or not old or not new:
        return False, "Ungültiger Projektname."
    if old == new:
        return True, "renamed"
    try:
        with conn:
            cur = conn.cursor()
            cur.execute("SELECT id FROM projects WHERE name = ?", (old,))
            if cur.fetchone() is None:
                return False, f"Projekt '{old}' existiert nicht."
            cur.execute("SELECT id FROM projects WHERE name = ?", (new,))
            merge = cur.fetchone() is not None
            cur.execute("UPDATE events SET project = ? WHERE project = ?", (new, old))
            cur.execute("UPDATE break_events SET project = ? WHERE project = ?", (new, old))
            # Tagesnotizen: Kollisionen (PK user_id+project+date) zuerst mergen.
            cur.execute(
                "SELECT o.user_id, o.date, o.note, o.transferred, o.transferred_at, "
                "n.note, n.transferred, n.transferred_at "
                "FROM daily_notes o JOIN daily_notes n "
                "ON n.user_id = o.user_id AND n.date = o.date AND n.project = ? "
                "WHERE o.project = ?",
                (new, old),
            )
            for uid, date, o_note, o_tr, o_at, n_note, n_tr, n_at in cur.fetchall():
                both = bool(o_tr) and bool(n_tr)
                at = max(filter(None, (o_at, n_at)), default=None) if both else None
                cur.execute(
                    "UPDATE daily_notes SET note = ?, transferred = ?, transferred_at = ? "
                    "WHERE user_id = ? AND project = ? AND date = ?",
                    (_merge_note_text(n_note, o_note), 1 if both else 0, at, uid, new, date),
                )
                cur.execute(
                    "DELETE FROM daily_notes WHERE user_id = ? AND project = ? AND date = ?",
                    (uid, old, date),
                )
            cur.execute("UPDATE daily_notes SET project = ? WHERE project = ?", (new, old))
            if merge:
                cur.execute("DELETE FROM projects WHERE name = ?", (old,))
            else:
                cur.execute("UPDATE projects SET name = ? WHERE name = ?", (new, old))
        logger.info("Projekt '%s' %s '%s'.", old, "zusammengeführt mit" if merge else "umbenannt in", new)
        return True, ("merged" if merge else "renamed")
    except Error as e:
        logger.error("Error renaming project '%s' -> '%s': %s", old, new, e)
        return False, f"Datenbankfehler: {e}"


def get_recent_notes(
    conn: sqlite3.Connection | None, user: str, project: str, limit: int = 8, exclude_date: str | None = None
) -> list[str]:
    """Die letzten ``limit`` unterschiedlichen, nicht-leeren Notizen eines Projekts (neueste zuerst)."""
    if not conn or not user or not project:
        return []
    cur = None
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT d.note FROM daily_notes d JOIN users u ON u.id = d.user_id "
            "WHERE u.name = ? AND d.project = ? AND TRIM(d.note) != '' AND d.date != ? "
            "ORDER BY d.date DESC",
            (user, project, exclude_date or ""),
        )
        seen: list[str] = []
        for (note,) in cur.fetchall():
            if note not in seen:
                seen.append(note)
            if len(seen) >= limit:
                break
        return seen
    except Error as e:
        logger.error("Error reading recent notes (%s/%s): %s", user, project, e)
        return []
    finally:
        if cur is not None:
            cur.close()


def find_overlapping_sessions(
    sessions: list[dict], start_dt, stop_dt, ignore_ids: set[int] | None = None
) -> list[dict]:
    """Filtert gepaarte Sessions, die sich mit [start_dt, stop_dt) überschneiden.

    Offene Enden gelten als unbegrenzt. ``ignore_ids`` = Event-IDs der gerade
    bearbeiteten Session (sie überschneidet sich nicht mit sich selbst).
    """
    ignore_ids = ignore_ids or set()
    ps = start_dt or datetime.min
    pe = stop_dt or datetime.max
    out = []
    for s in sessions:
        if s.get("start_id") in ignore_ids or s.get("stop_id") in ignore_ids:
            continue
        es = s.get("start_ts") or datetime.min
        ee = s.get("stop_ts") or datetime.max
        if ps < ee and es < pe:
            out.append(s)
    return out


def get_latest_open_start(conn: sqlite3.Connection | None, user: str, project: str) -> tuple[int, datetime] | None:
    """(event_id, timestamp) des jüngsten Start-Events von (user, project), falls danach kein Stop folgt."""
    if not conn or not user or not project:
        return None
    cur = None
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT e.id, e.event_type, e.timestamp FROM events e JOIN users u ON u.id = e.user_id "
            "WHERE u.name = ? AND e.project = ? ORDER BY e.timestamp DESC, e.id DESC LIMIT 1",
            (user, project),
        )
        row = cur.fetchone()
        if row is None or row[1] != "start":
            return None
        return row[0], datetime.strptime(row[2], TIMESTAMP_FORMAT)
    except (Error, ValueError) as e:
        logger.error("Error reading open start (%s/%s): %s", user, project, e)
        return None
    finally:
        if cur is not None:
            cur.close()


def get_last_stop_on_day(conn: sqlite3.Connection | None, user: str, day) -> datetime | None:
    """Spätester Stop-Zeitpunkt des Benutzers an ``day`` (alle Projekte) oder None."""
    if not conn or not user:
        return None
    lo = datetime.combine(day, datetime.min.time())
    hi = lo + timedelta(days=1)
    cur = None
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT MAX(e.timestamp) FROM events e JOIN users u ON u.id = e.user_id "
            "WHERE u.name = ? AND e.event_type = 'stop' AND e.timestamp >= ? AND e.timestamp < ?",
            (user, lo.strftime(TIMESTAMP_FORMAT), hi.strftime(TIMESTAMP_FORMAT)),
        )
        row = cur.fetchone()
        return datetime.strptime(row[0], TIMESTAMP_FORMAT) if row and row[0] else None
    except (Error, ValueError) as e:
        logger.error("Error reading last stop (%s/%s): %s", user, day, e)
        return None
    finally:
        if cur is not None:
            cur.close()
