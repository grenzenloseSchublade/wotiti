"""Dashboard: HTTP-Health-Check (app._dashboard_http_ok) und WAL-bewusster
Daten-Cache (stats_dashboard.get_cached_data)."""

import contextlib
import os
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import polars as pl

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))

import stats_dashboard as sd
from app import DASHBOARD_HEALTH_BODY, DASHBOARD_HEALTH_PATH, _dashboard_http_ok

# ---------------------------------------------------------------------------
# Health-Check: Der frühere nackte ``connect_ex`` wertete jeden Lauscher auf dem
# Port als laufendes Dashboard — inklusive fremder Dienste. Erst die erwartete
# Antwort des Health-Endpunkts zählt.
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def _http_server(health_body: bytes):
    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            ok = self.path == DASHBOARD_HEALTH_PATH
            body = health_body if ok else b"not found"
            self.send_response(200 if ok else 404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


def test_http_ok_against_real_health_endpoint():
    with _http_server(DASHBOARD_HEALTH_BODY) as port:
        assert _dashboard_http_ok(port) is True


def test_http_ok_rejects_wrong_body():
    """HTTP-Dienst mit 200, aber fremdem Inhalt → kein Dashboard."""
    with _http_server(b"welcome to something else") as port:
        assert _dashboard_http_ok(port) is False


def test_http_ok_rejects_silent_tcp_listener():
    """Nackter TCP-Lauscher ohne HTTP-Antwort (der alte False-Positive-Fall)."""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    try:
        assert _dashboard_http_ok(listener.getsockname()[1], timeout=0.1) is False
    finally:
        listener.close()


# ---------------------------------------------------------------------------
# Daten-Cache: Die App schreibt im WAL-Modus — Commits landen bis zum
# Checkpoint nur in der ``-wal``-Datei, die mtime der Haupt-DB bleibt konstant.
# Der Cache muss daher BEIDE Dateien beobachten, sonst zeigt die Auswertung bis
# zum App-Neustart veraltete Zahlen (auch nach Refresh-Klick).
# ---------------------------------------------------------------------------


def test_wal_touch_invalidates_dashboard_cache(tmp_path, monkeypatch):
    """„Commit" nur in die WAL-Datei (Haupt-DB-mtime unverändert) → der nächste
    get_cached_data-Aufruf liest neu statt den alten Cache zu liefern."""
    db = tmp_path / "app.db"
    db.write_bytes(b"")
    os.utime(db, (1000, 1000))

    reads = []
    monkeypatch.setattr(sd, "read_database", lambda p: reads.append(p) or pl.DataFrame({"user": ["u"]}))
    monkeypatch.setattr(sd, "_DATA_CACHE", {"db_path": None, "db_mtime": None, "data": None, "stats": {}})

    assert not sd.get_cached_data(str(db)).is_empty()
    sd.get_cached_data(str(db))
    assert len(reads) == 1  # nichts geändert → Cache-Treffer

    wal = tmp_path / "app.db-wal"
    wal.write_bytes(b"")
    os.utime(wal, (2000, 2000))
    assert sd._db_change_stamp(str(db)) == 2000  # Maximum aus Haupt-DB und WAL
    sd.get_cached_data(str(db))
    assert len(reads) == 2  # WAL-Touch invalidiert den Cache
