"""Fallback AI providers (OpenRouter, Cloudflare Workers AI, Groq, Ollama).

These providers use an OpenAI-compatible ``/chat/completions`` endpoint and are
only called when the primary Gemini client fails (for example with HTTP 503).
The local safety engine still checks every action; screenshots are never sent
to fallback providers (they receive text observations only).
"""
from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from ai.gemini_client import GeminiError

log = logging.getLogger(__name__)

_RETRY_STATUSES = {408, 409, 425, 429, 500, 502, 503, 504}


class ProviderError(RuntimeError):
    """A fallback provider call failed."""


def _error_detail(body: str) -> str:
    """Short, safe error text from a provider response body."""
    text = (body or "").strip()
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                return str(err.get("message") or err.get("code") or "")[:240]
            if isinstance(err, str):
                return err[:240]
            errors = data.get("errors")
            if isinstance(errors, list) and errors and isinstance(errors[0], dict):
                return str(errors[0].get("message") or "")[:240]
    except Exception:
        pass
    return " ".join(text.split())[:240]


class OpenAICompatibleProvider:
    """Minimal JSON chat client for an OpenAI-compatible endpoint."""

    def __init__(
        self,
        name: str,
        base_url: str,
        api_key: str,
        model: str,
        *,
        timeout_seconds: float = 60.0,
        max_retries: int = 1,
        max_output_tokens: int = 4096,
        headers: dict[str, str] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        transport: Callable[[str, dict, dict, float], tuple[int, str]] | None = None,
    ) -> None:
        self.name = name
        self.base_url = base_url
        self._api_key = api_key
        self.model = model
        self.timeout_seconds = float(timeout_seconds)
        self.max_retries = max(0, int(max_retries))
        self.max_output_tokens = int(max_output_tokens)
        self._headers = dict(headers or {})
        self._sleep = sleep
        self._transport = transport or self._default_transport
        self.usage: dict[str, int] = {"calls": 0, "failures": 0, "retries": 0}

    def __repr__(self) -> str:
        return f"OpenAICompatibleProvider(name={self.name!r}, model={self.model!r})"

    def _default_transport(self, url: str, payload: dict, headers: dict, timeout: float) -> tuple[int, str]:
        data = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return int(response.status), response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return int(exc.code), exc.read().decode("utf-8", "replace")

    def generate_text(
        self,
        prompt: str,
        *,
        system_instruction: str = "",
        images: list[Any] | None = None,
        max_output_tokens: int | None = None,
        json_mode: bool = True,
    ) -> str:
        """Ask the provider for text. ``images`` is ignored (text only)."""
        messages: list[dict[str, str]] = []
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        messages.append({"role": "user", "content": prompt})
        payload = {
            "model": self.model,
            "messages": messages,
            "max_tokens": int(max_output_tokens or self.max_output_tokens),
            "temperature": 0.1,
        }
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        headers.update(self._headers)

        errors: list[str] = []
        for attempt in range(self.max_retries + 1):
            self.usage["calls"] += 1
            status = 0
            body = ""
            try:
                status, body = self._transport(self.base_url, payload, headers, self.timeout_seconds)
            except Exception as exc:
                errors.append(f"{self.name}: {type(exc).__name__}: {str(exc)[:120]}")
                status = 503
            if status == 200:
                text = ""
                try:
                    data = json.loads(body)
                    content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content")
                    if isinstance(content, list):
                        content = "".join(
                            str(part.get("text", "")) for part in content if isinstance(part, dict)
                        )
                    text = str(content or "").strip()
                except Exception:
                    text = ""
                if text:
                    return text
                errors.append(f"{self.name}: empty response")
                status = 503
            else:
                detail = _error_detail(body)
                if status in (401, 403):
                    self.usage["failures"] += 1
                    raise ProviderError(f"{self.name} rejected the API key. {detail}".strip())
                errors.append(f"{self.name}: HTTP {status} {detail}".strip())
                if status not in _RETRY_STATUSES:
                    self.usage["failures"] += 1
                    raise ProviderError(errors[-1])
            if attempt < self.max_retries:
                self.usage["retries"] += 1
                self._sleep(min(1.5 * (2 ** attempt), 6.0))
        self.usage["failures"] += 1
        raise ProviderError(errors[-1] if errors else f"{self.name} failed.")


class FallbackAIClient:
    """Gemini first, then the configured fallback providers in order."""

    def __init__(self, primary: Any = None, providers: list[OpenAICompatibleProvider] | None = None) -> None:
        self.primary = primary
        self.providers = list(providers or [])
        self.model = getattr(primary, "model", "") or (self.providers[0].model if self.providers else "")
        self.fallback_models = tuple(getattr(primary, "fallback_models", ()) or ())
        self.last_model_used = ""
        self.last_provider_used = ""
        self.usage: dict[str, int] = {
            "calls": 0,
            "retries": 0,
            "failures": 0,
            "prompt_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
        }

    def __repr__(self) -> str:
        names = (["gemini"] if self.primary is not None else []) + [p.name for p in self.providers]
        return f"FallbackAIClient(providers={names!r})"

    def provider_names(self) -> list[str]:
        return (["gemini"] if self.primary is not None else []) + [p.name for p in self.providers]

    def list_models(self) -> list[dict[str, Any]]:
        if self.primary is None:
            raise GeminiError("Gemini is not configured; model listing is only available for Gemini.")
        return self.primary.list_models()

    def generate_text(
        self,
        prompt: str,
        *,
        system_instruction: str = "",
        images: list[Any] | None = None,
        max_output_tokens: int | None = None,
        json_mode: bool = True,
    ) -> str:
        errors: list[str] = []
        self.usage["calls"] += 1
        if self.primary is not None:
            try:
                text = self.primary.generate_text(
                    prompt,
                    system_instruction=system_instruction,
                    images=images,
                    max_output_tokens=max_output_tokens,
                    json_mode=json_mode,
                )
                self.last_model_used = getattr(self.primary, "last_model_used", "") or self.primary.model
                self.last_provider_used = "gemini"
                self._copy_usage()
                return text
            except GeminiError as exc:
                errors.append(f"gemini: {exc}")
                log.warning("Gemini failed; trying fallback AI providers. %s", str(exc)[:200])
            except Exception as exc:
                errors.append(f"gemini: {type(exc).__name__}: {str(exc)[:160]}")
                log.warning("Gemini error; trying fallback AI providers. %s", str(exc)[:200])
        for provider in self.providers:
            try:
                text = provider.generate_text(
                    prompt,
                    system_instruction=system_instruction,
                    images=None,  # screenshots are not sent to fallback providers
                    max_output_tokens=max_output_tokens,
                    json_mode=json_mode,
                )
                self.last_model_used = provider.model
                self.last_provider_used = provider.name
                log.info("Fallback AI provider '%s' answered.", provider.name)
                return text
            except Exception as exc:
                errors.append(f"{provider.name}: {exc}")
                log.warning("AI provider '%s' failed: %s", provider.name, str(exc)[:200])
        self.usage["failures"] += 1
        raise GeminiError("No AI provider returned a response. " + " | ".join(errors[-4:]))

    def _copy_usage(self) -> None:
        if self.primary is None:
            return
        for key in ("retries", "failures", "prompt_tokens", "output_tokens", "total_tokens"):
            try:
                self.usage[key] = int(self.primary.usage.get(key, 0))
            except Exception:
                pass
