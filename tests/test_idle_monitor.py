"""Tests für die plattformübergreifende Idle-Erkennung (src/idle_monitor.py).

Alle OS-Abhängigkeiten (subprocess, ctypes.windll, X11) werden gemonkeypatcht —
die Tests laufen dadurch deterministisch auf jeder Plattform.
"""

import ctypes
import os
import sys
import types

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src")))
import idle_monitor


def _completed(returncode, stdout):
    return lambda *a, **k: types.SimpleNamespace(returncode=returncode, stdout=stdout)


def _raise_oserror(*a, **k):
    raise OSError("exec fehlgeschlagen")


def _must_not_run(*a, **k):
    raise AssertionError("subprocess.run darf ohne Binary nicht aufgerufen werden")


@pytest.mark.parametrize(
    ("path", "run", "expected"),
    [
        ("/usr/bin/xprintidle", _completed(0, "1500\n"), 1.5),  # Millisekunden → Sekunden
        ("/usr/bin/xprintidle", _completed(0, "kein-zahlwert\n"), None),
        ("/usr/bin/xprintidle", _completed(1, ""), None),
        ("/usr/bin/xprintidle", _raise_oserror, None),
        (None, _must_not_run, None),
    ],
    ids=["ok", "garbage", "returncode", "oserror", "no_binary"],
)
def test_xprintidle_parsing_and_failures(monkeypatch, path, run, expected):
    monkeypatch.setattr(idle_monitor, "_xprintidle_path", path)
    monkeypatch.setattr(idle_monitor.subprocess, "run", run)
    assert idle_monitor._idle_seconds_xprintidle() == expected


def _fake_windll(last_input_tick, current_tick, api_ok=True):
    class _User32:
        @staticmethod
        def GetLastInputInfo(ref):
            ref._obj.dwTime = last_input_tick
            return 1 if api_ok else 0

    class _Kernel32:
        @staticmethod
        def GetTickCount():
            return current_tick

    return types.SimpleNamespace(user32=_User32(), kernel32=_Kernel32())


@pytest.mark.parametrize(
    ("last_input", "current", "expected"),
    [
        (1_000, 6_000, 5.0),
        # 32-Bit-Überlauf (~49,7 Tage): aktueller Tick UNTER dem letzten
        # Input-Tick → Differenz modulo 2^32 ist die echte Idle-Zeit.
        (4_000_000_000, 100, (2**32 - 4_000_000_000 + 100) / 1000),
        # Regression: ohne restype lieferte ctypes GetTickCount als c_int — ab
        # ~24,9 Tagen Uptime negativ, die Idle-Erkennung meldete dauerhaft 0.
        (2_147_483_648, 2_147_488_648 - 2**32, 5.0),
    ],
    ids=["normal", "wraparound", "signed_tick_after_24_days"],
)
def test_windows_idle_seconds(monkeypatch, last_input, current, expected):
    monkeypatch.setattr(sys, "platform", "win32")  # _idle_seconds_windows guardet auf sys.platform
    monkeypatch.setattr(ctypes, "windll", _fake_windll(last_input, current), raising=False)
    assert idle_monitor._idle_seconds_windows() == pytest.approx(expected)


def test_windows_api_failure_returns_none(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", _fake_windll(0, 0, api_ok=False), raising=False)
    assert idle_monitor._idle_seconds_windows() is None


def test_get_idle_seconds_backend_chain(monkeypatch):
    """Linux: X11 vor xprintidle, sonst None; Windows → Windows-Backend; andere → None."""
    monkeypatch.setattr(idle_monitor, "_idle_seconds_windows", lambda: 3.0)
    x11 = {"v": 7.0}
    xprint = {"v": 2.5}
    monkeypatch.setattr(idle_monitor, "_idle_seconds_x11", lambda: x11["v"])
    monkeypatch.setattr(idle_monitor, "_idle_seconds_xprintidle", lambda: xprint["v"])

    monkeypatch.setattr(sys, "platform", "linux")
    assert idle_monitor.get_idle_seconds() == 7.0
    x11["v"] = None
    assert idle_monitor.get_idle_seconds() == 2.5
    xprint["v"] = None
    assert idle_monitor.get_idle_seconds() is None

    monkeypatch.setattr(sys, "platform", "win32")
    assert idle_monitor.get_idle_seconds() == 3.0
    monkeypatch.setattr(sys, "platform", "darwin")
    assert idle_monitor.get_idle_seconds() is None
