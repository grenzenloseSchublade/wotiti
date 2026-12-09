"""KI-Assistent (ai_assist): Schlüssel-Ablage und -Herkunft, Endpunkt-Sicherheit,
Anbieter-Migration, Anfrage-Formate, Fehlerabbildung, Einstellungen."""

import io
import json
import urllib.error
import urllib.request
from tkinter import Tk

import pytest

import ai_assist
import utils
from utils import _validate_config, load_config


@pytest.fixture(autouse=True)
def _no_env_keys(monkeypatch):
    for name in ("WOTITI_AI_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _no_network(req, timeout):
    raise AssertionError(f"unerwartete Anfrage an {req.full_url}")


# ---------------------------------------------------------------------------
# Schlüssel: Ablage, Herkunft, Transport
# ---------------------------------------------------------------------------


def test_key_storage_roundtrip_and_no_plaintext_fallback(monkeypatch):
    stored = ai_assist.protect_key("sk-test-123")
    assert stored and "sk-test-123" not in stored
    assert ai_assist.unprotect_key(stored) == "sk-test-123"
    assert ai_assist.unprotect_key("dpapi:kaputt") == ""  # fremdes Konto/Rechner → leer, kein Absturz
    # Windows: scheitert DPAPI, wird NICHT still im Klartext/b64 gespeichert.
    monkeypatch.setattr(ai_assist, "key_is_encrypted", lambda: True)

    def _fail(data, protect):
        raise OSError("DPAPI")

    monkeypatch.setattr(ai_assist, "_dpapi", _fail)
    with pytest.raises(ai_assist.AIError, match="nicht gespeichert"):
        ai_assist.protect_key("sk-test-123")


def test_env_key_precedence(monkeypatch):
    cfg = {"ai_api_key": ai_assist.protect_key("sk-stored")}
    assert ai_assist.resolve_api_key({**cfg, "ai_provider": "anthropic"}) == ("sk-stored", "Einstellungen")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-anth")
    assert ai_assist.resolve_api_key({**cfg, "ai_provider": "openai"}) == (
        "sk-openai",
        "Umgebungsvariable OPENAI_API_KEY",
    )
    assert ai_assist.resolve_api_key({**cfg, "ai_provider": "anthropic"})[0] == "sk-anth"
    # Anbieter-Schlüssel gehen nie an fremde Dienste
    for prov in ("compatible", "local"):
        assert ai_assist.resolve_api_key({**cfg, "ai_provider": prov})[0] == "sk-stored"
    monkeypatch.setenv("WOTITI_AI_KEY", "sk-wotiti")
    for prov in ai_assist.PROVIDERS:
        assert ai_assist.resolve_api_key({**cfg, "ai_provider": prov})[0] == "sk-wotiti"


def test_key_only_over_https_except_localhost():
    ai_assist.check_endpoint("https://api.anthropic.com/v1/messages", sends_key=True)
    ai_assist.check_endpoint("http://localhost:11434/v1/chat/completions", sends_key=True)
    ai_assist.check_endpoint("http://192.168.1.5:11434/v1/chat/completions", sends_key=False)
    with pytest.raises(ai_assist.AIError, match="https"):
        ai_assist.check_endpoint("http://example.com/v1/messages", sends_key=True)
    with pytest.raises(ai_assist.AIError, match="Ungültige"):
        ai_assist.check_endpoint("ftp://x", sends_key=False)


def test_redirects_are_refused():
    handler = ai_assist._NoRedirect()
    req = urllib.request.Request("https://a.example/v1", headers={"x-api-key": "sk"})
    assert handler.redirect_request(req, None, 307, "", {}, "https://evil.example/") is None


# ---------------------------------------------------------------------------
# Config: Migration und Standardwerte
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("", "local"),
        ("http://localhost:11434/v1", "local"),
        ("http://127.0.0.1:1234/v1", "local"),
        ("http://192.168.1.5:11434/v1", "local"),
        ("https://api.openai.com/v1", "openai"),
        ("https://api.mistral.ai/v1", "compatible"),
    ],
)
def test_migrate_legacy_openai_provider(url, expected):
    old = {k: v for k, v in utils.DEFAULT_CONFIG.items() if k != "ai_provider_version"}
    cfg = _validate_config({**old, "ai_provider": "openai", "ai_base_url": url, "ai_model": "llama3.2"})
    assert cfg["ai_provider"] == expected
    assert cfg["ai_base_url"] == url  # Adresse bleibt
    assert cfg["ai_model"] == "llama3.2"
    assert cfg["ai_provider_version"] == 2


def test_load_config_migrates_file_without_marker_only_once():
    old = {k: v for k, v in utils.DEFAULT_CONFIG.items() if k != "ai_provider_version"}
    old.update(ai_provider="openai", ai_base_url="")
    with open(utils.CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(old, f)
    cfg = load_config()
    assert cfg["ai_provider"] == "local"
    cfg["ai_provider"] = "openai"  # neu gewähltes OpenAI …
    utils.save_config(cfg)
    assert load_config()["ai_provider"] == "openai"  # … bleibt OpenAI nach Neustart


def test_validate_provider_and_model_defaults():
    base = utils.DEFAULT_CONFIG
    cfg = _validate_config({**base, "ai_provider": "gemini", "ai_model": ""})
    assert (cfg["ai_provider"], cfg["ai_model"]) == ("anthropic", "claude-haiku-5-5")
    assert _validate_config({**base, "ai_provider": "openai", "ai_model": ""})["ai_model"] == "gpt-6-luna"
    assert _validate_config({**base, "ai_provider": "local", "ai_model": " "})["ai_model"] == "llama3.2"
    assert _validate_config({**base, "ai_provider": "compatible", "ai_model": ""})["ai_model"] == ""


# ---------------------------------------------------------------------------
# Anfrage und Antwort
# ---------------------------------------------------------------------------


def test_anthropic_request_shape():
    url, headers, body = ai_assist.build_request({"ai_provider": "anthropic", "ai_model": ""}, "Projekt: X", "sk")
    assert url == "https://api.anthropic.com/v1/messages"
    assert headers["x-api-key"] == "sk" and "authorization" not in headers
    assert headers["anthropic-version"] == ai_assist.ANTHROPIC_VERSION
    assert body == {
        "model": "claude-haiku-5-5",
        "max_tokens": 1024,
        "system": ai_assist.SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": "Projekt: X"}],
        "output_config": {"effort": "low"},
    }


@pytest.mark.parametrize(
    ("provider", "base", "url"),
    [
        ("openai", "", "https://api.openai.com/v1/chat/completions"),
        ("compatible", "https://api.mistral.ai/v1/", "https://api.mistral.ai/v1/chat/completions"),
        (
            "compatible",
            "https://openrouter.ai/api/v1/chat/completions",
            "https://openrouter.ai/api/v1/chat/completions",
        ),
        ("local", "", "http://localhost:11434/v1/chat/completions"),
    ],
)
def test_openai_format_body_is_minimal(provider, base, url):
    cfg = {"ai_provider": provider, "ai_base_url": base, "ai_model": "m"}
    got_url, headers, body = ai_assist.build_request(cfg, "hi", "sk", system="SYS")
    assert got_url == url
    assert headers["authorization"] == "Bearer sk"
    assert set(body) == {"model", "messages"}  # kein max_tokens
    assert body["messages"] == [{"role": "system", "content": "SYS"}, {"role": "user", "content": "hi"}]


@pytest.mark.parametrize(
    ("cfg", "problem"),
    [
        ({"ai_provider": "anthropic"}, "Schlüssel"),
        ({"ai_provider": "openai"}, "Schlüssel"),
        ({"ai_provider": "compatible", "ai_base_url": "https://x.example/v1", "ai_model": "m"}, "Schlüssel"),
        ({"ai_provider": "compatible", "ai_model": "m"}, "Adresse"),
        ({"ai_provider": "compatible", "ai_base_url": "https://x.example/v1"}, "Modell"),
    ],
)
def test_config_problem_blocks_sending(cfg, problem):
    assert problem in ai_assist.config_problem(cfg)
    with pytest.raises(ai_assist.AIError, match=problem):
        ai_assist.complete(cfg, "x", opener=_no_network)


def test_local_completes_without_key():
    seen = {}

    def opener(req, timeout):
        seen["url"] = req.full_url
        seen["headers"] = {k.lower(): v for k, v in req.header_items()}
        seen["body"] = json.loads(req.data)
        return _Resp(json.dumps({"choices": [{"message": {"content": "Ok."}}]}).encode())

    cfg = {"ai_provider": "local", "ai_model": "", "ai_api_key": ""}
    assert ai_assist.complete(cfg, "x", opener=opener) == "Ok."
    assert seen["url"] == "http://localhost:11434/v1/chat/completions"
    assert "authorization" not in seen["headers"]
    assert seen["body"]["model"] == "llama3.2" and "max_tokens" not in seen["body"]


def test_parse_response_variants():
    ok = {"content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": " Text "}]}
    assert ai_assist.parse_response("anthropic", ok) == "Text"
    with pytest.raises(ai_assist.AIError, match="abgelehnt"):
        ai_assist.parse_response("anthropic", {"stop_reason": "refusal", "content": []})
    with pytest.raises(ai_assist.AIError, match="Leere"):
        ai_assist.parse_response("openai", {"choices": []})
    assert ai_assist.parse_response("openai", {"choices": [{"message": {"content": "A"}}]}) == "A"


def test_complete_success_and_http_error():
    cfg = {"ai_provider": "anthropic", "ai_api_key": ai_assist.protect_key("sk")}
    prompt = ai_assist.build_user_prompt("Bug gefixt", "Website", "1:30")
    assert prompt == "Projekt: Website\nDauer: 1:30\nStichpunkte:\nBug gefixt"
    seen = {}

    def opener(req, timeout):
        seen["body"] = json.loads(req.data)
        return _Resp(json.dumps({"content": [{"type": "text", "text": "Fertig."}]}).encode())

    assert ai_assist.complete(cfg, prompt, opener=opener) == "Fertig."
    assert seen["body"]["messages"][0]["content"] == prompt

    def failing(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b'{"error":{"message":"bad"}}'))

    with pytest.raises(ai_assist.AIError, match="401.*ungültig.*bad"):
        ai_assist.complete(cfg, "x", opener=failing)


# ---------------------------------------------------------------------------
# Einstellungen
# ---------------------------------------------------------------------------


@pytest.fixture
def app():
    from app import App

    root = Tk()
    inst = App(root)
    yield inst
    root.destroy()


def _walk(win):
    stack = [win]
    while stack:
        w = stack.pop()
        stack.extend(w.winfo_children())
        yield w


def test_settings_provider_switch_prefills_and_key_saved_encrypted(app):
    from tkinter import Toplevel

    app.open_settings()
    win = [w for w in app.master.winfo_children() if isinstance(w, Toplevel) and w.title() == "Einstellungen"][-1]
    combos = [w for w in _walk(win) if w.winfo_class() == "TCombobox"]
    prov = next(c for c in combos if ai_assist.PROVIDER_LABELS["anthropic"] in c.cget("values"))
    model = next(c for c in combos if "claude-haiku-5-5" in c.cget("values"))
    url = next(w for w in _walk(win) if w.winfo_class() == "Entry" and w.get() == ai_assist.ANTHROPIC_URL)
    assert model.get() == "claude-haiku-5-5"

    def pick(p):
        prov.set(ai_assist.PROVIDER_LABELS[p])
        prov.event_generate("<<ComboboxSelected>>")

    pick("openai")
    assert model.get() == "gpt-6-luna" and url.get() == ai_assist.OPENAI_URL
    pick("local")
    assert model.get() == "llama3.2" and url.get() == "http://localhost:11434/v1"
    pick("compatible")
    assert model.get() == "" and url.get() == ""
    url.insert(0, "https://api.mistral.ai/v1")
    model.set("mistral-small-latest")
    pick("openai")  # eigene Werte bleiben
    assert url.get() == "https://api.mistral.ai/v1" and model.get() == "mistral-small-latest"
    pick("local")
    url.delete(0, "end")
    url.insert(0, "http://localhost:11434/v1")
    model.set("qwen2.5")
    next(w for w in _walk(win) if w.winfo_class() == "Entry" and w.cget("show") == "*").insert(0, "sk-geheim")
    next(w for w in _walk(win) if w.winfo_class() == "Button" and w.cget("text") == "Speichern").invoke()
    cfg = load_config()
    assert cfg["ai_provider"] == "local"
    assert cfg["ai_base_url"] == ""  # Standard wird nicht festgeschrieben
    assert cfg["ai_model"] == "qwen2.5"
    assert "sk-geheim" not in json.dumps(cfg)
    assert ai_assist.unprotect_key(cfg["ai_api_key"]) == "sk-geheim"
