"""Build the AI client from config: Gemini primary plus optional fallbacks."""
from __future__ import annotations

from typing import Any

from ai.fallback_client import FallbackAIClient, OpenAICompatibleProvider
from ai.gemini_client import GeminiClient, GeminiError

DEFAULT_CLOUDFLARE_MODEL = "@cf/meta/llama-3.3-70b-instruct-fp8-fast"
DEFAULT_ORDER = ("gemini", "cloudflare", "openrouter")


def build_provider(name: str, config: Any) -> OpenAICompatibleProvider | None:
    """Return a configured fallback provider, or None when it is not set up."""
    name = (name or "").strip().lower()
    timeout = float(getattr(config, "timeout_seconds", 60) or 60)
    retries = max(0, min(int(getattr(config, "max_retries", 1) or 0), 2))
    max_out = int(getattr(config, "max_output_tokens", 4096) or 4096)
    common = dict(timeout_seconds=timeout, max_retries=retries, max_output_tokens=max_out)

    if name == "openrouter":
        if not getattr(config, "openrouter_enabled", False):
            return None
        key = str(getattr(config, "openrouter_api_key", "") or "").strip()
        if not key:
            return None
        return OpenAICompatibleProvider(
            "openrouter",
            "https://openrouter.ai/api/v1/chat/completions",
            key,
            str(getattr(config, "openrouter_model", "") or "openrouter/free"),
            **common,
        )

    if name == "cloudflare":
        if not getattr(config, "cloudflare_enabled", False):
            return None
        key = str(getattr(config, "cloudflare_api_key", "") or "").strip()
        account = str(getattr(config, "cloudflare_account_id", "") or "").strip()
        if not key or not account:
            return None
        return OpenAICompatibleProvider(
            "cloudflare",
            f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1/chat/completions",
            key,
            str(getattr(config, "cloudflare_model", "") or DEFAULT_CLOUDFLARE_MODEL),
            **common,
        )

    if name == "groq":
        if not getattr(config, "groq_enabled", False):
            return None
        key = str(getattr(config, "groq_api_key", "") or "").strip()
        if not key:
            return None
        return OpenAICompatibleProvider(
            "groq",
            "https://api.groq.com/openai/v1/chat/completions",
            key,
            str(getattr(config, "groq_model", "") or "llama-3.3-70b-versatile"),
            **common,
        )

    if name == "ollama":
        if not getattr(config, "ollama_enabled", False):
            return None
        base = str(getattr(config, "ollama_base_url", "") or "http://localhost:11434/v1").rstrip("/")
        if not base.lower().startswith(("http://", "https://")):
            return None
        return OpenAICompatibleProvider(
            "ollama",
            base + "/chat/completions",
            "",
            str(getattr(config, "ollama_model", "") or "llama3.2"),
            **common,
        )
    return None


def _ordered_providers(config: Any) -> list[OpenAICompatibleProvider]:
    order = getattr(config, "ai_provider_order", None) or DEFAULT_ORDER
    providers: list[OpenAICompatibleProvider] = []
    for raw_name in order:
        name = str(raw_name).strip().lower()
        if not name or name == "gemini":
            continue
        provider = build_provider(name, config)
        if provider is not None and all(p.name != provider.name for p in providers):
            providers.append(provider)
    return providers


def build_ai_client(config: Any) -> FallbackAIClient:
    """Gemini first; enabled fallback providers are used only if Gemini fails."""
    primary = None
    if str(getattr(config, "gemini_api_key", "") or "").strip():
        primary = GeminiClient(
            api_key=config.gemini_api_key,
            model=str(getattr(config, "gemini_model", "") or "gemini-2.5-flash"),
            fallback_models=tuple(getattr(config, "gemini_fallback_models", ()) or ()),
            timeout_seconds=float(getattr(config, "timeout_seconds", 60) or 60),
            max_retries=int(getattr(config, "max_retries", 2) or 0),
            max_output_tokens=int(getattr(config, "max_output_tokens", 4096) or 4096),
        )
    providers = _ordered_providers(config)
    if primary is None and not providers:
        raise GeminiError(
            "No AI provider is configured. Add GEMINI_API_KEY, or enable OpenRouter/Cloudflare "
            "in api_keys.env."
        )
    return FallbackAIClient(primary, providers)


def check_ai(config: Any) -> dict[str, Any]:
    """Connection test for Gemini and every enabled fallback provider."""
    from ai.model_manager import check_gemini

    report: dict[str, Any] = {
        "ok": False,
        "provider": "",
        "model": "",
        "available_count": 0,
        "warnings": [],
        "gemini": {},
        "fallbacks": [],
        "error": None,
    }
    gemini_report = check_gemini(config) if str(getattr(config, "gemini_api_key", "") or "").strip() else {
        "ok": False, "error": "GEMINI_API_KEY is not set."
    }
    report["gemini"] = {
        key: gemini_report.get(key) for key in ("ok", "model", "available_count", "warnings", "error")
    }
    if gemini_report.get("ok"):
        report.update(
            ok=True,
            provider="gemini",
            model=gemini_report.get("model", ""),
            available_count=gemini_report.get("available_count", 0),
            warnings=list(gemini_report.get("warnings", [])),
        )
    for provider in _ordered_providers(config):
        entry = {"provider": provider.name, "model": provider.model, "ok": False, "error": ""}
        try:
            text = provider.generate_text(
                'Reply with JSON: {"ok": true}',
                system_instruction="You are a connection test. Return JSON only.",
                max_output_tokens=48,
            )
            entry["ok"] = bool(text.strip())
            if not entry["ok"]:
                entry["error"] = "empty response"
        except Exception as exc:
            entry["error"] = str(exc)[:240]
        report["fallbacks"].append(entry)
        if entry["ok"] and not report["ok"]:
            report.update(ok=True, provider=provider.name, model=provider.model)
    if not report["ok"]:
        report["error"] = report["gemini"].get("error") or "No AI provider is available."
    return report
