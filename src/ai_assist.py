"""Optionaler KI-Assistent: Stichpunkte zu Buchungstexten ausformulieren.

Bewusst nur Standardbibliothek (``urllib``) — kein zusätzliches Paket in der
PyInstaller-EXE. Zwei Anfrage-Formate, vier Anbieter:

* ``anthropic``  — Claude Messages API (``POST /v1/messages``).
* ``openai``     — OpenAI Chat Completions (``https://api.openai.com/v1``).
* ``compatible`` — andere OpenAI-kompatible Dienste (Mistral, Gemini,
  OpenRouter ...); Adresse gibt der Nutzer ein. Azure OpenAI wird NICHT
  unterstützt (anderes URL-Schema, ``api-key``-Header).
* ``local``      — lokale Modelle (Ollama ``http://localhost:11434/v1``,
  LM Studio ``http://localhost:1234/v1``), ohne Schlüssel und Datenabfluss.

API-Schlüssel: nie im Code/der EXE. Er wird in der Config gespeichert —
unter Windows per DPAPI (``CryptProtectData``) an das Benutzerkonto gebunden
verschlüsselt, d. h. eine kopierte ``config.json`` ist auf einem anderen
Konto/Rechner wertlos. Auf anderen Systemen nur Base64 (Hinweis im Dialog).
Umgebungsvariablen haben Vorrang: ``WOTITI_AI_KEY`` immer, dazu
``ANTHROPIC_API_KEY`` (Anthropic) bzw. ``OPENAI_API_KEY`` (OpenAI).

Gesendet werden nur die Stichpunkte, der Projektname und optional die Dauer —
keine Namen, keine Uhrzeiten. Der Dialog zeigt den exakten Text vor dem Senden.
"""

from __future__ import annotations

import base64
import contextlib
import ipaddress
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
OPENAI_URL = "https://api.openai.com/v1"
LOCAL_URL = "http://localhost:11434/v1"

# Reihenfolge = Reihenfolge in der Anbieter-Auswahl.
PROVIDERS = ("anthropic", "openai", "compatible", "local")
PROVIDER_LABELS = {
    "anthropic": "Anthropic (Claude)",
    "openai": "OpenAI (GPT)",
    "compatible": "Andere (OpenAI-kompatibel: Mistral, Gemini, OpenRouter...)",
    "local": "Lokal (Ollama / LM Studio)",
}
# Modell-Vorschläge je Anbieter (erster Eintrag = Standard). OpenAI laut
# https://developers.openai.com/api/docs/models (Stand 12/2026): gpt-6-luna
# = günstigstes Modell für kurze Aufgaben, gpt-6.2-sol = Alltags-Modell.
MODEL_SUGGESTIONS = {
    "anthropic": ("claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"),
    "openai": ("gpt-6-luna", "gpt-6.2-sol"),
    "compatible": (),
    "local": ("llama3.2", "qwen2.5", "mistral"),
}
DEFAULT_MODELS = {p: (MODEL_SUGGESTIONS[p] or ("",))[0] for p in PROVIDERS}
DEFAULT_URLS = {"anthropic": ANTHROPIC_URL, "openai": OPENAI_URL, "compatible": "", "local": LOCAL_URL}
# Anbieter, die ohne Schlüssel nicht funktionieren (lokal: nie nötig).
KEY_REQUIRED = frozenset({"anthropic", "openai", "compatible"})
_ENV_KEYS = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}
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


def provider_of(cfg: dict) -> str:
    """Anbieter aus der Config; Unbekanntes → ``anthropic``."""
    provider = cfg.get("ai_provider", "anthropic")
    return provider if provider in PROVIDERS else "anthropic"


def resolve_api_key(cfg: dict) -> tuple[str, str]:
    """(Schlüssel, Herkunft) — Umgebungsvariable vor gespeichertem Wert.

    ``WOTITI_AI_KEY`` gilt immer, ``ANTHROPIC_API_KEY``/``OPENAI_API_KEY`` nur
    beim jeweiligen Anbieter (ein OpenAI-Schlüssel geht nie an Mistral & Co.).
    """
    env_names = ["WOTITI_AI_KEY"]
    if provider_of(cfg) in _ENV_KEYS:
        env_names.append(_ENV_KEYS[provider_of(cfg)])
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


def is_local_address(url: str) -> bool:
    """True für leere Adresse, localhost und private Netze (LAN-Ollama)."""
    url = (url or "").strip()
    if not url:
        return True
    host = urllib.parse.urlparse(url if "://" in url else "http://" + url).hostname or ""
    if host in _LOCAL_HOSTS or host.endswith(".local") or "." not in host:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback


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
    """Vollständige Anfrage-URL; ``""``, wenn (bei »Andere«) keine Adresse da ist."""
    provider = provider_of(cfg)
    base = (cfg.get("ai_base_url") or "").strip().rstrip("/") or DEFAULT_URLS[provider]
    if not base:
        return ""
    if provider == "anthropic":
        return base if base.endswith("/v1/messages") else base + "/v1/messages"
    # Wer die komplette Endpunkt-URL einträgt, bekommt sie nicht doppelt.
    return base if base.endswith("/chat/completions") else base + "/chat/completions"


def model_for(cfg: dict) -> str:
    return (cfg.get("ai_model") or "").strip() or DEFAULT_MODELS[provider_of(cfg)]


def config_problem(cfg: dict) -> str:
    """Nutzerlesbarer Grund, warum (noch) nicht gesendet werden kann, sonst ``""``."""
    provider = provider_of(cfg)
    if not endpoint_for(cfg):
        return "Keine Adresse angegeben (Einstellungen › KI)."
    if not model_for(cfg):
        return "Kein Modell angegeben (Einstellungen › KI)."
    if provider in KEY_REQUIRED and not resolve_api_key(cfg)[0]:
        return "Kein API-Schlüssel hinterlegt (Einstellungen › KI)."
    return ""


def build_request(cfg: dict, user_text: str, api_key: str, system: str = SYSTEM_PROMPT) -> tuple[str, dict, dict]:
    """(URL, Header, Body) — getrennt testbar und für die Vorschau nutzbar."""
    provider = provider_of(cfg)
    model = model_for(cfg)
    url = endpoint_for(cfg)
    headers = {"content-type": "application/json"}
    if provider == "anthropic":
        headers["x-api-key"] = api_key
        headers["anthropic-version"] = ANTHROPIC_VERSION
        body = {
            "model": model,
            "max_tokens": 1024,
            "system": system,
            "messages": [{"role": "user", "content": user_text}],
            # Kurzer Umformulier-Job: wenig Denkaufwand = schnell + günstig.
            "output_config": {"effort": "low"},
        }
    else:
        if api_key:
            headers["authorization"] = f"Bearer {api_key}"
        # Bewusst minimal: neuere OpenAI-Modelle lehnen ``max_tokens`` ab
        # (nur noch ``max_completion_tokens``), kompatible Dienste kennen
        # wiederum oft nur ``max_tokens`` — also keins von beiden senden.
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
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


def complete(cfg: dict, user_text: str, opener=None, system: str = SYSTEM_PROMPT) -> str:
    """Schickt ``user_text`` an den konfigurierten Endpunkt und liefert den Text."""
    provider = provider_of(cfg)
    problem = config_problem(cfg)
    if problem:
        raise AIError(problem)
    api_key, _src = resolve_api_key(cfg)
    url, headers, body = build_request(cfg, user_text, api_key, system=system)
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


def complete_async(
    master,
    cfg: dict,
    user_text: str,
    on_done: Callable[[str | None, str | None], None],
    system: str = SYSTEM_PROMPT,
) -> None:
    """Wie :func:`complete`, aber im Worker-Thread; ``on_done(text, error)``
    läuft per ``master.after`` wieder im Tk-Thread."""

    def _worker() -> None:
        try:
            result, err = complete(cfg, user_text, system=system), None
        except AIError as e:
            result, err = None, str(e)
        except Exception as e:  # noqa: BLE001 — nie den Worker-Thread sterben lassen
            logger.exception("KI-Anfrage fehlgeschlagen")
            result, err = None, f"Unerwarteter Fehler: {e}"
        # RuntimeError: Hauptfenster bereits zerstört.
        with contextlib.suppress(RuntimeError):
            master.after(0, lambda: on_done(result, err))

    threading.Thread(target=_worker, daemon=True, name="ai-request").start()
