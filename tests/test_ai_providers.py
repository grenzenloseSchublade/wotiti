"""KI-Anbieter: Migration, Anfrage-Formate, Schlüssel-Herkunft, Einstellungen."""

import io
import json
from tkinter import Tk

import pytest

import ai_assist
import utils
from utils import _validate_config, load_config


@pytest.fixture(autouse=True)
def _no_env_keys(monkeypatch):
    for name in ("WOTITI_AI_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)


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


def test_new_openai_provider_is_not_migrated_again():
    cfg = _validate_config({**utils.DEFAULT_CONFIG, "ai_provider": "openai", "ai_base_url": ""})
    assert cfg["ai_provider"] == "openai"


def test_load_config_migrates_file_without_marker():
    old = {k: v for k, v in utils.DEFAULT_CONFIG.items() if k != "ai_provider_version"}
    old.update(ai_provider="openai", ai_base_url="")
    with open(utils.CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(old, f)
    cfg = load_config()
    assert cfg["ai_provider"] == "local"
    utils.save_config(cfg)
    assert load_config()["ai_provider"] == "local"
    cfg["ai_provider"] = "openai"
    utils.save_config(cfg)
    assert load_config()["ai_provider"] == "openai"  # bleibt OpenAI nach Neustart


def test_empty_model_gets_provider_default():
    base = utils.DEFAULT_CONFIG
    assert _validate_config({**base, "ai_provider": "openai", "ai_model": ""})["ai_model"] == "gpt-6-luna"
    assert _validate_config({**base, "ai_provider": "local", "ai_model": " "})["ai_model"] == "llama3.2"
    assert _validate_config({**base, "ai_provider": "compatible", "ai_model": ""})["ai_model"] == ""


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


def test_anthropic_body_unchanged():
    _url, headers, body = ai_assist.build_request({"ai_provider": "anthropic", "ai_model": ""}, "x", "sk")
    assert headers["anthropic-version"] == "2026-10-21"
    assert body["max_tokens"] == 1024 and body["output_config"] == {"effort": "low"}
    assert body["model"] == "claude-haiku-5-5" and body["system"] == ai_assist.SYSTEM_PROMPT


def test_env_key_precedence(monkeypatch):
    stored = ai_assist.protect_key("sk-stored")
    cfg = {"ai_api_key": stored}
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-anth")
    assert ai_assist.resolve_api_key({**cfg, "ai_provider": "openai"}) == (
        "sk-openai",
        "Umgebungsvariable OPENAI_API_KEY",
    )
    assert ai_assist.resolve_api_key({**cfg, "ai_provider": "anthropic"})[0] == "sk-anth"
    # OpenAI-Schlüssel geht nie an fremde Dienste
    assert ai_assist.resolve_api_key({**cfg, "ai_provider": "compatible"})[0] == "sk-stored"
    monkeypatch.setenv("WOTITI_AI_KEY", "sk-wotiti")
    for prov in ai_assist.PROVIDERS:
        assert ai_assist.resolve_api_key({**cfg, "ai_provider": prov})[0] == "sk-wotiti"


@pytest.mark.parametrize("provider", ["anthropic", "openai", "compatible"])
def test_key_required_except_local(provider):
    cfg = {"ai_provider": provider, "ai_base_url": "https://x.example/v1", "ai_model": "m"}
    assert "Schlüssel" in ai_assist.config_problem(cfg)
    with pytest.raises(ai_assist.AIError, match="Kein API-Schlüssel"):
        ai_assist.complete(cfg, "x")


def test_compatible_needs_address_and_model():
    assert "Adresse" in ai_assist.config_problem({"ai_provider": "compatible", "ai_model": "m"})
    assert "Modell" in ai_assist.config_problem({"ai_provider": "compatible", "ai_base_url": "https://x.example/v1"})


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_local_completes_without_key():
    seen = {}

    def opener(req, timeout):
        seen["headers"] = {k.lower(): v for k, v in req.header_items()}
        seen["body"] = json.loads(req.data)
        return _Resp(json.dumps({"choices": [{"message": {"content": "Ok."}}]}).encode())

    cfg = {"ai_provider": "local", "ai_model": "", "ai_api_key": ""}
    assert ai_assist.complete(cfg, "x", opener=opener) == "Ok."
    assert "authorization" not in seen["headers"]
    assert "max_tokens" not in seen["body"]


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


def test_settings_provider_switch_prefills(app):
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
    assert "gpt-6.2-sol" in model.cget("values")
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
    next(w for w in _walk(win) if w.winfo_class() == "Button" and w.cget("text") == "Speichern").invoke()
    cfg = load_config()
    assert cfg["ai_provider"] == "local"
    assert cfg["ai_base_url"] == ""  # Standard wird nicht festgeschrieben
    assert cfg["ai_model"] == "qwen2.5"
