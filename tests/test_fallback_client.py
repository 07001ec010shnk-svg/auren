"""Fallback AI provider tests: OpenAI-compatible providers and the fallback client."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from ai.fallback_client import FallbackAIClient, OpenAICompatibleProvider, ProviderError
from ai.gemini_client import GeminiAuthError, GeminiError
from ai.provider_factory import build_ai_client, build_provider, check_ai
from app.config import load_config


def _ok_body(text: str) -> str:
    return json.dumps({"choices": [{"message": {"role": "assistant", "content": text}}]})


class _Transport:
    def __init__(self, replies):
        self.replies = list(replies)
        self.requests: list[tuple] = []

    def __call__(self, url, payload, headers, timeout):
        self.requests.append((url, payload, headers, timeout))
        reply = self.replies.pop(0) if self.replies else (200, _ok_body('{"ok": true}'))
        if isinstance(reply, Exception):
            raise reply
        return reply


def _provider(transport, **kwargs):
    return OpenAICompatibleProvider(
        "openrouter",
        "https://openrouter.ai/api/v1/chat/completions",
        "secret-key",
        "openrouter/free",
        transport=transport,
        sleep=lambda _s: None,
        **kwargs,
    )


def test_provider_sends_messages_and_returns_content():
    transport = _Transport([(200, _ok_body('{"type": "finish"}'))])
    provider = _provider(transport)

    text = provider.generate_text("do the thing", system_instruction="sys rules", max_output_tokens=128)

    assert text == '{"type": "finish"}'
    url, payload, headers, timeout = transport.requests[0]
    assert url == "https://openrouter.ai/api/v1/chat/completions"
    assert payload["model"] == "openrouter/free"
    assert payload["messages"] == [
        {"role": "system", "content": "sys rules"},
        {"role": "user", "content": "do the thing"},
    ]
    assert payload["max_tokens"] == 128
    assert headers["Authorization"] == "Bearer secret-key"
    assert "secret-key" not in repr(provider)
    assert provider.usage["calls"] == 1


def test_provider_retries_transient_error_then_succeeds():
    transport = _Transport([
        (503, json.dumps({"error": {"message": "high demand"}})),
        (200, _ok_body("second time")),
    ])
    provider = _provider(transport, max_retries=1)
    assert provider.generate_text("hi") == "second time"
    assert provider.usage["retries"] == 1
    assert provider.usage["failures"] == 0
    assert len(transport.requests) == 2


def test_provider_auth_error_stops_without_retry():
    transport = _Transport([(401, '{"error": {"message": "bad key"}}')])
    provider = _provider(transport, max_retries=2)
    with pytest.raises(ProviderError, match="rejected the API key"):
        provider.generate_text("hi")
    assert len(transport.requests) == 1
    assert provider.usage["failures"] == 1


def test_provider_unknown_model_error_is_reported_without_retry():
    transport = _Transport([(404, '{"errors": [{"message": "Model not found"}]}')])
    provider = _provider(transport, max_retries=2)
    with pytest.raises(ProviderError, match="Model not found"):
        provider.generate_text("hi")
    assert len(transport.requests) == 1


def test_provider_empty_response_is_an_error():
    transport = _Transport([(200, _ok_body("")), (200, _ok_body("  "))])
    provider = _provider(transport, max_retries=1)
    with pytest.raises(ProviderError, match="empty response"):
        provider.generate_text("hi")
    assert len(transport.requests) == 2


def test_provider_handles_network_exception_and_retries():
    transport = _Transport([TimeoutError("timed out"), (200, _ok_body("late"))])
    provider = _provider(transport, max_retries=1)
    assert provider.generate_text("hi") == "late"


class _Primary:
    def __init__(self, reply=None, error=None):
        self.model = "gemini-test"
        self.fallback_models = ("gemini-b",)
        self.last_model_used = ""
        self.usage = {"calls": 0, "retries": 0, "failures": 0, "prompt_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        self.reply = reply
        self.error = error
        self.calls: list[dict] = []

    def generate_text(self, prompt, **kwargs):
        self.calls.append({"prompt": prompt, **kwargs})
        if self.error is not None:
            raise self.error
        self.last_model_used = self.model
        return self.reply


class _Provider:
    def __init__(self, name="openrouter", reply='{"ok": true}', error=None):
        self.name = name
        self.model = f"{name}-model"
        self.reply = reply
        self.error = error
        self.calls: list[dict] = []

    def generate_text(self, prompt, **kwargs):
        self.calls.append({"prompt": prompt, **kwargs})
        if self.error is not None:
            raise self.error
        return self.reply


def test_fallback_used_when_primary_fails_and_no_images_are_sent():
    primary = _Primary(error=GeminiError("503 UNAVAILABLE"))
    provider = _Provider(reply='{"type": "wait"}')
    client = FallbackAIClient(primary, [provider])
    sentinel = object()

    text = client.generate_text("pick an action", system_instruction="sys", images=[sentinel])

    assert text == '{"type": "wait"}'
    assert client.last_provider_used == "openrouter"
    assert client.last_model_used == "openrouter-model"
    assert primary.calls[0]["images"] == [sentinel]
    assert provider.calls[0]["images"] is None
    assert provider.calls[0]["system_instruction"] == "sys"
    assert "openrouter" in repr(client)


def test_primary_success_does_not_call_fallback():
    primary = _Primary(reply="from gemini")
    provider = _Provider()
    client = FallbackAIClient(primary, [provider])
    assert client.generate_text("hi") == "from gemini"
    assert client.last_provider_used == "gemini"
    assert client.last_model_used == "gemini-test"
    assert provider.calls == []


def test_fallback_order_and_all_failed_error():
    primary = _Primary(error=GeminiAuthError("bad key"))
    first = _Provider("openrouter", error=ProviderError("openrouter: HTTP 503 busy"))
    second = _Provider("cloudflare", reply="from cloudflare")
    client = FallbackAIClient(primary, [first, second])
    assert client.generate_text("hi") == "from cloudflare"
    assert client.last_provider_used == "cloudflare"

    failing = FallbackAIClient(primary, [first, _Provider("cloudflare", error=ProviderError("cloudflare down"))])
    with pytest.raises(GeminiError) as excinfo:
        failing.generate_text("hi")
    message = str(excinfo.value)
    assert "No AI provider returned a response." in message
    assert "openrouter" in message and "cloudflare" in message


def _config(**overrides):
    base = dict(
        gemini_api_key="g-key",
        gemini_model="gemini-a",
        gemini_fallback_models=("gemini-b",),
        timeout_seconds=10,
        max_retries=1,
        max_output_tokens=512,
        ai_provider_order=("gemini", "openrouter", "cloudflare"),
        openrouter_enabled=True,
        openrouter_api_key="or-key",
        openrouter_model="openrouter/free",
        cloudflare_enabled=True,
        cloudflare_api_key="cf-key",
        cloudflare_account_id="acc123",
        cloudflare_model="@cf/meta/llama-3.3-70b-instruct-fp8-fast",
        groq_enabled=False,
        groq_api_key="",
        groq_model="llama-3.3-70b-versatile",
        ollama_enabled=False,
        ollama_base_url="http://localhost:11434/v1",
        ollama_model="llama3.2",
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_build_ai_client_orders_providers_and_needs_account_id():
    client = build_ai_client(_config())
    assert client.provider_names() == ["gemini", "openrouter", "cloudflare"]
    cloudflare = client.providers[1]
    assert cloudflare.base_url == "https://api.cloudflare.com/client/v4/accounts/acc123/ai/v1/chat/completions"
    assert cloudflare.model == "@cf/meta/llama-3.3-70b-instruct-fp8-fast"

    # Missing account id or disabled switch -> provider skipped.
    assert build_provider("cloudflare", _config(cloudflare_account_id="")) is None
    assert build_provider("openrouter", _config(openrouter_enabled=False)) is None
    assert build_provider("openrouter", _config(openrouter_api_key="")) is None
    assert build_provider("unknown", _config()) is None
    assert build_ai_client(_config(openrouter_enabled=False, cloudflare_enabled=False)).providers == []


def test_build_ai_client_without_gemini_key_still_uses_fallbacks():
    client = build_ai_client(_config(gemini_api_key=""))
    assert client.primary is None
    assert client.provider_names() == ["openrouter", "cloudflare"]
    with pytest.raises(GeminiError):
        client.list_models()


def test_build_ai_client_without_any_provider_raises():
    with pytest.raises(GeminiError, match="No AI provider is configured"):
        build_ai_client(_config(gemini_api_key="", openrouter_enabled=False, cloudflare_enabled=False))


def test_groq_and_ollama_builders():
    groq = build_provider(
        "groq", _config(groq_enabled=True, groq_api_key="gsk", groq_model="llama-3.3-70b-versatile")
    )
    assert groq is not None and groq.base_url == "https://api.groq.com/openai/v1/chat/completions"
    assert build_provider("groq", _config(groq_enabled=True, groq_api_key="")) is None

    ollama = build_provider("ollama", _config(ollama_enabled=True, ollama_base_url="http://localhost:11434/v1/"))
    assert ollama is not None and ollama.base_url == "http://localhost:11434/v1/chat/completions"
    assert build_provider("ollama", _config(ollama_enabled=False)) is None


def test_check_ai_reports_gemini_failure_and_working_fallback(monkeypatch):
    monkeypatch.setattr(
        "ai.model_manager.check_gemini",
        lambda config: {"ok": False, "error": "Gemini 503", "available": [], "warnings": []},
    )
    transport = _Transport([(200, _ok_body('{"ok": true}'))])
    monkeypatch.setattr(
        OpenAICompatibleProvider,
        "_default_transport",
        lambda self, url, payload, headers, timeout: transport(url, payload, headers, timeout),
    )
    report = check_ai(_config(cloudflare_enabled=False))
    assert report["ok"] is True
    assert report["provider"] == "openrouter"
    assert report["gemini_ok"] is False if "gemini_ok" in report else True
    assert report["fallbacks"] == [{"provider": "openrouter", "model": "openrouter/free", "ok": True, "error": ""}]


def test_config_reads_provider_settings_and_hides_keys(monkeypatch):
    for name, value in (
        ("GEMINI_API_KEY", "g-test-key"),
        ("AI_PROVIDER_ORDER", "gemini,openrouter,cloudflare"),
        ("OPENROUTER_ENABLED", "1"),
        ("OPENROUTER_API_KEY", "or-secret"),
        ("OPENROUTER_MODEL", "openrouter/free"),
        ("CLOUDFLARE_ENABLED", "true"),
        ("CLOUDFLARE_API_KEY", "cf-secret"),
        ("CLOUDFLARE_ACCOUNT_ID", "acc-1"),
        ("CLOUDFLARE_MODEL", "@cf/meta/llama-3.3-70b-instruct-fp8-fast"),
        ("GROQ_ENABLED", "0"),
        ("GROQ_API_KEY", ""),
        ("OLLAMA_ENABLED", "0"),
    ):
        monkeypatch.setenv(name, value)
    config = load_config(use_keyring=False)
    assert config.openrouter_enabled is True
    assert config.cloudflare_enabled is True
    assert config.cloudflare_account_id == "acc-1"
    assert config.ai_provider_order == ("gemini", "openrouter", "cloudflare")
    assert config.groq_enabled is False
    assert "or-secret" not in repr(config)
    assert "cf-secret" not in repr(config)
    assert "g-test-key" not in repr(config)
