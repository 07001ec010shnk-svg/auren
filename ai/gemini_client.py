"""Google Gemini client (official google-genai SDK).

Handles model fallback, bounded retries, timeouts and usage accounting.
Keys are never logged. The client only returns text; validation happens in
``ai.response_validator``.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable

log = logging.getLogger(__name__)


class GeminiError(RuntimeError):
    """A Gemini call failed after all allowed attempts."""


class GeminiAuthError(GeminiError):
    """The Gemini API key was rejected."""


class GeminiClient:
    def __init__(
        self,
        api_key: str,
        model: str,
        fallback_models: tuple[str, ...] | list[str] = (),
        *,
        timeout_seconds: float = 60.0,
        max_retries: int = 2,
        max_output_tokens: int = 4096,
        sdk_client: Any = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._api_key = api_key
        self.model = model
        self.fallback_models = tuple(fallback_models or ())
        self.timeout_seconds = float(timeout_seconds)
        self.max_retries = max(0, int(max_retries))
        self.max_output_tokens = int(max_output_tokens)
        self._sdk_client = sdk_client
        self._sleep = sleep
        self.last_model_used = ""
        self.usage: dict[str, int] = {
            "calls": 0,
            "retries": 0,
            "failures": 0,
            "prompt_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
        }

    def __repr__(self) -> str:
        return f"GeminiClient(model={self.model!r}, fallbacks={self.fallback_models!r})"

    # ---- SDK access -------------------------------------------------------
    def _sdk(self):
        if self._sdk_client is None:
            try:
                from google import genai
                from google.genai import types
            except Exception as exc:  # pragma: no cover
                raise GeminiError("The google-genai package is not installed.") from exc
            self._sdk_client = genai.Client(
                api_key=self._api_key,
                http_options=types.HttpOptions(timeout=int(self.timeout_seconds * 1000)),
            )
        return self._sdk_client

    def _model_chain(self) -> list[str]:
        chain: list[str] = []
        for name in (self.model, *self.fallback_models):
            name = (name or "").strip()
            if name and name not in chain:
                chain.append(name)
        return chain

    # ---- model discovery --------------------------------------------------
    def list_models(self) -> list[dict[str, Any]]:
        """List models available to this key, with supported actions."""
        sdk = self._sdk()
        models: list[dict[str, Any]] = []
        try:
            pager = sdk.models.list()
            for model in pager:
                name = str(getattr(model, "name", "") or "")
                if name.startswith("models/"):
                    name = name[len("models/"):]
                actions = (
                    getattr(model, "supported_actions", None)
                    or getattr(model, "supported_generation_methods", None)
                    or []
                )
                models.append(
                    {
                        "name": name,
                        "display_name": str(getattr(model, "display_name", "") or ""),
                        "actions": [str(a) for a in actions],
                        "input_token_limit": int(getattr(model, "input_token_limit", 0) or 0),
                        "output_token_limit": int(getattr(model, "output_token_limit", 0) or 0),
                    }
                )
        except Exception as exc:
            raise self._wrap_error(exc, "list models") from exc
        return models

    # ---- generation -------------------------------------------------------
    @staticmethod
    def _error_code(exc: Exception) -> int | None:
        for attr in ("code", "status_code"):
            value = getattr(exc, attr, None)
            if isinstance(value, int):
                return value
        text = str(exc)
        for code in (400, 401, 403, 404, 429, 500, 502, 503, 504):
            if str(code) in text[:200]:
                return code
        lowered = text.lower()
        if "timeout" in lowered or "timed out" in lowered or "deadline" in lowered:
            return 504
        if "connection" in lowered or "network" in lowered or "unavailable" in lowered:
            return 503
        return None

    def _wrap_error(self, exc: Exception, action: str) -> GeminiError:
        code = self._error_code(exc)
        short = " ".join(str(exc).split())[:300]
        if code in (401, 403):
            return GeminiAuthError(
                "Gemini rejected the API key. Check GEMINI_API_KEY in .env or update it in Settings."
            )
        if code == 429:
            return GeminiError("Gemini rate limit reached. Wait a moment and try again.")
        if code == 404:
            return GeminiError("The selected Gemini model is not available to this API key.")
        if code == 400:
            return GeminiError(f"Gemini rejected the request: {short}")
        return GeminiError(f"Gemini could not {action}: {short or type(exc).__name__}")

    def generate_text(
        self,
        prompt: str,
        *,
        system_instruction: str = "",
        images: list[Any] | None = None,
        max_output_tokens: int | None = None,
        json_mode: bool = True,
    ) -> str:
        """Generate text with model fallback and bounded retries."""
        sdk = self._sdk()
        try:
            from google.genai import types

            contents: list[Any] = [prompt]
            if images:
                contents.extend(images)
            config = types.GenerateContentConfig(
                system_instruction=system_instruction or None,
                max_output_tokens=int(max_output_tokens or self.max_output_tokens),
                response_mime_type="application/json" if json_mode else None,
            )
        except Exception:
            types = None  # custom SDK injection in tests
            contents = [prompt] + list(images or [])
            config = {
                "system_instruction": system_instruction or None,
                "max_output_tokens": int(max_output_tokens or self.max_output_tokens),
                "response_mime_type": "application/json" if json_mode else None,
            }

        errors: list[str] = []
        for model in self._model_chain():
            for attempt in range(self.max_retries + 1):
                try:
                    self.usage["calls"] += 1
                    if types is not None and sdk is self._sdk_client and hasattr(sdk, "models"):
                        response = sdk.models.generate_content(model=model, contents=contents, config=config)
                    else:
                        response = sdk.models.generate_content(model=model, contents=contents, config=config)
                    text = getattr(response, "text", None)
                    if not text:
                        raise GeminiError("Gemini returned an empty response.")
                    self.last_model_used = model
                    self._record_usage(response)
                    return text
                except GeminiError as exc:
                    errors.append(f"{model}: {exc}")
                    if "empty response" not in str(exc):
                        raise
                    code = 503
                except Exception as exc:
                    wrapped = self._wrap_error(exc, "generate a response")
                    code = self._error_code(exc)
                    if isinstance(wrapped, GeminiAuthError):
                        self.usage["failures"] += 1
                        raise wrapped from exc
                    errors.append(f"{model}: {wrapped}")
                    if code in (400, 404):
                        # Model-specific problem: do not retry this model; try next.
                        break
                    if code not in (429, 500, 502, 503, 504, None):
                        break
                if attempt < self.max_retries:
                    self.usage["retries"] += 1
                    delay = min(1.5 * (2 ** attempt), 8.0)
                    log.info("Retrying Gemini (%s) in %.1fs", model, delay)
                    self._sleep(delay)
            log.warning("Gemini model '%s' failed; trying the next model if available.", model)
        self.usage["failures"] += 1
        raise GeminiError(
            "Gemini did not return a response after retries. " + (" | ".join(errors[-3:]) if errors else "")
        )

    def _record_usage(self, response: Any) -> None:
        meta = getattr(response, "usage_metadata", None)
        if meta is None:
            return
        prompt = int(getattr(meta, "prompt_token_count", 0) or 0)
        output = int(getattr(meta, "candidates_token_count", 0) or 0)
        total = int(getattr(meta, "total_token_count", 0) or prompt + output)
        self.usage["prompt_tokens"] += prompt
        self.usage["output_tokens"] += output
        self.usage["total_tokens"] += total
