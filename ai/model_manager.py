"""Model discovery and capability checks for Gemini models."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ai.gemini_client import GeminiClient, GeminiError

# Substrings that mark a model as not usable for chat/vision generation.
_NON_CHAT_HINTS = (
    "embedding", "imagen", "veo", "lyria", "tts", "aqa", "audio", "native-audio",
    "image", "deep-research", "deep research", "learnlm",
)
_GENERATE_ACTIONS = {"generatecontent", "generate_content", "generate"}


@dataclass
class ModelSelection:
    model: str
    available: list[str] = field(default_factory=list)
    fallbacks: tuple[str, ...] = ()
    warnings: list[str] = field(default_factory=list)
    verified: bool = True


class ModelManager:
    def __init__(self, client: GeminiClient, preferred: str, fallbacks: tuple[str, ...] | list[str] = ()) -> None:
        self.client = client
        self.preferred = preferred
        self.fallbacks = tuple(fallbacks or ())

    @staticmethod
    def supports_generation(info: dict[str, Any]) -> bool:
        actions = [str(a).lower() for a in (info.get("actions") or [])]
        if actions:
            return any(a in _GENERATE_ACTIONS for a in actions)
        return True  # unknown: let the call decide

    @classmethod
    def is_chat_capable(cls, info: dict[str, Any]) -> bool:
        name = str(info.get("name", "")).lower()
        if any(hint in name for hint in _NON_CHAT_HINTS):
            return False
        return cls.supports_generation(info)

    def select(self) -> ModelSelection:
        """List models and choose the preferred one (or the first working fallback)."""
        models = self.client.list_models()
        chat_models = [m["name"] for m in models if self.is_chat_capable(m)]
        available_set = set(chat_models)
        warnings: list[str] = []
        candidates = [self.preferred, *self.fallbacks]
        chosen = ""
        if not chat_models:
            raise GeminiError("No usable Gemini chat model is available to this API key.")
        for candidate in candidates:
            if candidate in available_set:
                chosen = candidate
                break
        if not chosen:
            gemini = [m for m in chat_models if "gemini" in m.lower()]
            if gemini:
                chosen = gemini[0]
                warnings.append(
                    f"Configured model '{self.preferred}' is not available. Using '{chosen}' instead."
                )
            else:
                raise GeminiError("No usable Gemini chat model is available to this API key.")
        if chosen != self.preferred and self.preferred in available_set:
            pass
        elif chosen != self.preferred and not warnings:
            warnings.append(f"Preferred model '{self.preferred}' is not available. Using '{chosen}'.")
        remaining = tuple(m for m in candidates[1:] if m != chosen and m in available_set)
        if chosen in self.fallbacks:
            remaining = tuple(m for m in self.fallbacks if m != chosen and m in available_set)
        return ModelSelection(
            model=chosen,
            available=chat_models,
            fallbacks=remaining,
            warnings=warnings,
        )

    def apply(self, selection: ModelSelection) -> None:
        self.client.model = selection.model
        self.client.fallback_models = selection.fallbacks
        self.preferred = selection.model


def check_gemini(config: Any) -> dict[str, Any]:
    """Validate the key and pick a working model. Returns a JSON-safe report."""
    from ai.gemini_client import GeminiClient as Client

    client = Client(
        api_key=config.gemini_api_key,
        model=config.gemini_model,
        fallback_models=config.gemini_fallback_models,
        timeout_seconds=config.timeout_seconds,
        max_retries=1,
        max_output_tokens=256,
    )
    manager = ModelManager(client, config.gemini_model, config.gemini_fallback_models)
    try:
        selection = manager.select()
        manager.apply(selection)
        # Real call proves the key works for generation, not only listing.
        probe = client.generate_text(
            'Reply with JSON: {"ok": true}',
            system_instruction="You are a connection test. Return JSON only.",
            max_output_tokens=64,
        )
        return {
            "ok": True,
            "model": client.model,
            "warnings": selection.warnings,
            "available_count": len(selection.available),
            "available": selection.available[:40],
            "probe": probe[:200],
        }
    except GeminiError as exc:
        return {"ok": False, "error": str(exc), "available": [], "warnings": []}
