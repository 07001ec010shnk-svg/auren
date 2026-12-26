"""Turn a natural-language instruction into an InterpretedIntent."""
from __future__ import annotations

from ai.gemini_client import GeminiClient
from ai.prompt_manager import PromptManager
from ai.response_validator import ResponseValidator, ResponseValidationError
from models.tasks import InterpretedIntent


class TaskInterpreter:
    def __init__(
        self,
        gemini: GeminiClient,
        validator: ResponseValidator | None = None,
        prompts: PromptManager | None = None,
    ) -> None:
        self.gemini = gemini
        self.validator = validator or ResponseValidator()
        self.prompts = prompts or PromptManager()

    def interpret(self, text: str) -> InterpretedIntent:
        text = (text or "").strip()
        if not text:
            raise ResponseValidationError("The instruction is empty.")
        intent = self.validator.generate(
            self.gemini,
            prompt=f"<user_instruction>\n{text}\n</user_instruction>",
            system_instruction=self.prompts.interpreter_system(InterpretedIntent),
            model_cls=InterpretedIntent,
            max_output_tokens=1200,
        )
        if not intent.goal.strip():
            intent.goal = text
        if not intent.summary.strip():
            intent.summary = intent.goal
        return intent
