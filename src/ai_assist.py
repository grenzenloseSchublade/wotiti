"""Optionaler KI-Assistent: Stichpunkte zu Buchungstexten ausformulieren.

Bewusst nur Standardbibliothek (``urllib``) — kein zusätzliches Paket in der
PyInstaller-EXE. Zwei Anbieter-Formate:

* ``anthropic`` — Claude Messages API (``POST /v1/messages``).
* ``openai``    — OpenAI-kompatible Endpunkte, v. a. lokale Modelle
  (Ollama ``http://localhost:11434/v1``, LM Studio ``http://localhost:1234/v1``),
  die ohne Schlüssel und ohne Datenabfluss laufen.

API-Schlüssel: nie im Code/der EXE. Er wird in der Config gespeichert —
unter Windows per DPAPI (``CryptProtectData``) an das Benutzerkonto gebunden
verschlüsselt, d. h. eine kopierte ``config.json`` ist auf einem anderen
Konto/Rechner wertlos. Auf anderen Systemen nur Base64 (Hinweis im Dialog).
Umgebungsvariablen (``WOTITI_AI_KEY``, bei Anthropic auch
``ANTHROPIC_API_KEY``) haben Vorrang.

Gesendet werden nur die Stichpunkte, der Projektname und optional die Dauer —
keine Namen, keine Uhrzeiten. Der Dialog zeigt den exakten Text vor dem Senden.
"""

from __future__ import annotations

import base64
import contextlib
import json
import logging
import os
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable

logger = logging.getLogger(__name__)

ANTHROPIC_URL = "https://api.anthropic.com"
ANTHROPIC_VERSION = "2026-10-21"
DEFAULT_MODELS = {"anthropic": "claude-haiku-5-5", "openai": "llama3.2"}
DEFAULT_URLS = {"anthropic": ANTHROPIC_URL, "openai": "http://localhost:11434/v1"}
TIMEOUT_S = 45

SYSTEM_PROMPT = (
    "Du formulierst Buchungstexte für eine Arbeitszeiterfassung. Aus den Stichpunkten "
    "wird EIN sachlicher, knapper Text auf Deutsch (höchstens 35 Wörter, keine "
    "Aufzählungszeichen, keine Anrede, nichts erfinden, Fachbegriffe beibehalten). "
    "Gib nur den Buchungstext aus."
)


class AIError(Exception):
    """Fehler mit nutzerlesbarer (deutscher) Meldung."""


# ---------------------------------------------------------------------------
# Schlüssel-Ablage
# ---------------------------------------------------------------------------


def _dpapi(data: bytes, protect: bool) -> bytes:
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    class DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = DataBlob()
    crypt32 = ctypes.windll.crypt32
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    # Flag 0x1 = CRYPTPROTECT_UI_FORBIDDEN (nie ein Dialog).
    if not fn(ctypes.byref(blob_in), None, None, None, None, 0x1, ctypes.byref(blob_out)):
        raise OSError("DPAPI fehlgeschlagen")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32 = ctypes.windll.kernel32
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))


def key_is_encrypted() -> bool:
    """True, wenn der Schlüssel auf diesem System echt verschlüsselt wird."""
    return sys.platform.startswith("win")


def protect_key(key: str) -> str:
    """Schlüssel für die Config verpacken (``dpapi:`` bzw. ``b64:``)."""
    key = (key or "").strip()
    if not key:
        return ""
    raw = key.encode("utf-8")
    if key_is_encrypted():
        # Unter Windows NIE still auf Klartext zurückfallen.
        try:
            return "dpapi:" + base64.b64encode(_dpapi(raw, protect=True)).decode("ascii")
        except OSError as e:
            logger.warning("DPAPI-Verschlüsselung fehlgeschlagen: %s", e)
            raise AIError("Schlüssel konnte nicht verschlüsselt werden — nicht gespeichert.") from e
    return "b64:" + base64.b64encode(raw).decode("ascii")


def unprotect_key(stored: str) -> str:
    """Gegenstück zu :func:`protect_key`; ``""`` bei leerem/defektem Wert."""
    stored = (stored or "").strip()
    try:
        if stored.startswith("dpapi:"):
            return _dpapi(base64.b64decode(stored[6:]), protect=False).decode("utf-8")
        if stored.startswith("b64:"):
            return base64.b64decode(stored[4:]).decode("utf-8")
    except (OSError, ValueError, AttributeError) as e:
        # Anderes Benutzerkonto / anderer Rechner: DPAPI kann nicht entschlüsseln.
        logger.warning("Gespeicherter KI-Schlüssel nicht lesbar: %s", e)
    return ""


def resolve_api_key(cfg: dict) -> tuple[str, str]:
    """(Schlüssel, Herkunft) — Umgebungsvariable vor gespeichertem Wert."""
    env_names = ["WOTITI_AI_KEY"]
    if cfg.get("ai_provider", "anthropic") == "anthropic":
        env_names.append("ANTHROPIC_API_KEY")
    for name in env_names:
        val = os.environ.get(name, "").strip()
        if val:
            return val, f"Umgebungsvariable {name}"
    key = unprotect_key(cfg.get("ai_api_key", ""))
    return key, ("Einstellungen" if key else "")


# ---------------------------------------------------------------------------
# Anfrage
# ---------------------------------------------------------------------------


def build_user_prompt(keywords: str, project: str, duration: str = "") -> str:
    lines = [f"Projekt: {project}"]
    if duration:
        lines.append(f"Dauer: {duration}")
    lines.append("Stichpunkte:")
    lines.append((keywords or "").strip())
    return "\n".join(lines)


_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


def check_endpoint(url: str, sends_key: bool) -> None:
    """Schlüssel nur über HTTPS senden (Ausnahme: lokaler Rechner)."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise AIError(f"Ungültige Adresse: {url}")
    if sends_key and parsed.scheme != "https" and parsed.hostname not in _LOCAL_HOSTS:
        raise AIError("API-Schlüssel wird nur über https:// gesendet (Ausnahme: localhost).")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Weiterleitungen ablehnen — urllib würde den Schlüssel-Header sonst an
    das Weiterleitungsziel mitschicken."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: PLR0913
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def endpoint_for(cfg: dict) -> str:
    provider = cfg.get("ai_provider", "anthropic")
    base = (cfg.get("ai_base_url") or "").strip().rstrip("/") or DEFAULT_URLS[provider]
    if provider == "anthropic":
        return base + "/v1/messages"
    return base + "/chat/completions"


def build_request(cfg: dict, user_text: str, api_key: str) -> tuple[str, dict, dict]:
    """(URL, Header, Body) — getrennt testbar und für die Vorschau nutzbar."""
    provider = cfg.get("ai_provider", "anthropic")
    model = (cfg.get("ai_model") or "").strip() or DEFAULT_MODELS[provider]
    url = endpoint_for(cfg)
    headers = {"content-type": "application/json"}
    if provider == "anthropic":
        headers["x-api-key"] = api_key
        headers["anthropic-version"] = ANTHROPIC_VERSION
        body = {
            "model": model,
            "max_tokens": 1024,
            "system": SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": user_text}],
            # Kurzer Umformulier-Job: wenig Denkaufwand = schnell + günstig.
            "output_config": {"effort": "low"},
        }
    else:
        if api_key:
            headers["authorization"] = f"Bearer {api_key}"
        body = {
            "model": model,
            "max_tokens": 400,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_text},
            ],
        }
    return url, headers, body


_HTTP_HINTS = {
    400: "Anfrage abgelehnt (Modell/Adresse prüfen).",
    401: "API-Schlüssel ungültig.",
    403: "Schlüssel hat keine Berechtigung.",
    404: "Endpunkt oder Modell nicht gefunden (URL/Modell prüfen).",
    429: "Zu viele Anfragen oder Guthaben aufgebraucht — später erneut versuchen.",
    529: "Dienst überlastet — später erneut versuchen.",
}


def parse_response(provider: str, data: dict) -> str:
    if provider == "anthropic":
        if data.get("stop_reason") == "refusal":
            raise AIError("Das Modell hat die Anfrage abgelehnt.")
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
    else:
        choices = data.get("choices") or []
        text = ((choices[0] or {}).get("message") or {}).get("content", "") if choices else ""
    text = (text or "").strip()
    if not text:
        raise AIError("Leere Antwort erhalten.")
    return text


def complete(cfg: dict, user_text: str, opener=None) -> str:
    """Schickt ``user_text`` an den konfigurierten Endpunkt und liefert den Text."""
    provider = cfg.get("ai_provider", "anthropic")
    api_key, _src = resolve_api_key(cfg)
    if provider == "anthropic" and not api_key:
        raise AIError("Kein API-Schlüssel hinterlegt (Einstellungen › KI).")
    url, headers, body = build_request(cfg, user_text, api_key)
    check_endpoint(url, sends_key=bool(api_key))
    opener = opener or _OPENER.open
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
    try:
        with opener(req, timeout=TIMEOUT_S) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = ""
        with contextlib.suppress(ValueError, AttributeError, OSError):
            detail = json.loads(e.read().decode("utf-8")).get("error", {}).get("message", "")
        hint = _HTTP_HINTS.get(e.code) or ("Serverfehler — später erneut versuchen." if e.code >= 500 else "")
        logger.warning("KI-Anfrage HTTP %s: %s", e.code, detail)
        raise AIError(f"HTTP {e.code}: {hint} {detail}".strip()) from e
    except urllib.error.URLError as e:
        raise AIError(f"Keine Verbindung zu {url}: {e.reason}") from e
    except TimeoutError as e:
        raise AIError("Zeitüberschreitung — keine Antwort erhalten.") from e
    except ValueError as e:
        raise AIError("Antwort war kein gültiges JSON.") from e
    return parse_response(provider, data)


def complete_async(master, cfg: dict, user_text: str, on_done: Callable[[str | None, str | None], None]) -> None:
    """Wie :func:`complete`, aber im Worker-Thread; ``on_done(text, error)``
    läuft per ``master.after`` wieder im Tk-Thread."""

    def _worker() -> None:
        try:
            result, err = complete(cfg, user_text), None
        except AIError as e:
            result, err = None, str(e)
        except Exception as e:  # noqa: BLE001 — nie den Worker-Thread sterben lassen
            logger.exception("KI-Anfrage fehlgeschlagen")
            result, err = None, f"Unerwarteter Fehler: {e}"
        # RuntimeError: Hauptfenster bereits zerstört.
        with contextlib.suppress(RuntimeError):
            master.after(0, lambda: on_done(result, err))

    threading.Thread(target=_worker, daemon=True, name="ai-request").start()
