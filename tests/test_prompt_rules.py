"""Prompt rules: do not invent years or other details the user did not say."""
from __future__ import annotations


class _Model:
    @classmethod
    def model_json_schema(cls):
        return {"type": "object"}


def test_prompts_forbid_added_years_and_details():
    from ai.prompt_manager import PromptManager

    manager = PromptManager()
    interpreter = manager.interpreter_system(_Model).lower()
    planner = manager.planner_system(_Model).lower()
    next_action = manager.next_action_system().lower()
    assert "never add a year" in interpreter
    assert "never add details the user did not say" in planner
    assert "never add details the user did not say" in next_action
    for text in (interpreter, planner, next_action):
        assert "2024" not in text
