"""Parse and validate Gemini JSON output into Pydantic models."""
from __future__ import annotations

import json
import re
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


class ResponseValidationError(RuntimeError):
    """Gemini returned something that does not match the required schema."""


def extract_json(text: str) -> str:
    """Pull the first JSON object out of a model reply."""
    raw = (text or "").strip()
    if not raw:
        raise ResponseValidationError("Empty response.")
    fenced = _FENCE_RE.search(raw)
    if fenced:
        raw = fenced.group(1).strip()
    if raw.startswith("{") and raw.endswith("}"):
        return raw
    # Find the first decodable JSON object in the text.
    decoder = json.JSONDecoder()
    for index, char in enumerate(raw):
        if char == "{":
            try:
                _, end = decoder.raw_decode(raw[index:])
                return raw[index : index + end]
            except json.JSONDecodeError:
                continue
    raise ResponseValidationError("No JSON object was found in the response.")


class ResponseValidator:
    def __init__(self, max_attempts: int = 2) -> None:
        self.max_attempts = max(1, int(max_attempts))

    def parse(self, text: str, model_cls: type[T]) -> T:
        candidate = extract_json(text)
        try:
            return model_cls.model_validate_json(candidate)
        except ValidationError as exc:
            details = "; ".join(
                f"{'.'.join(str(p) for p in err.get('loc', ()))}: {err.get('msg', '')}"
                for err in exc.errors()[:4]
            )
            raise ResponseValidationError(f"Invalid {model_cls.__name__}: {details}") from exc

    def generate(
        self,
        client: Any,
        *,
        prompt: str,
        system_instruction: str,
        model_cls: type[T],
        images: list[Any] | None = None,
        max_output_tokens: int | None = None,
    ) -> T:
        """Ask Gemini, validate, and retry once with feedback if the JSON is bad."""
        feedback = ""
        last_error: Exception | None = None
        for _attempt in range(self.max_attempts):
            raw = client.generate_text(
                prompt + feedback,
                system_instruction=system_instruction,
                images=images,
                max_output_tokens=max_output_tokens,
            )
            try:
                return self.parse(raw, model_cls)
            except ResponseValidationError as exc:
                last_error = exc
                feedback = (
                    f"\n\nYour previous reply could not be used ({exc}). "
                    "Reply again with ONLY a valid JSON object that matches the schema."
                )
        raise ResponseValidationError(str(last_error) if last_error else "Invalid model response.")
