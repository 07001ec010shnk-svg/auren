"""Planning, next-action selection, replanning, verification and summaries.

Every call goes through the ResponseValidator, so model output is always
Pydantic-validated before the orchestrator sees it.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from ai.gemini_client import GeminiClient
from ai.prompt_manager import PromptManager
from ai.response_validator import ResponseValidator
from models.actions import Action
from models.tasks import CompletionCheck, InterpretedIntent, TaskPlan


class SummaryNote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str


class TaskPlanner:
    def __init__(
        self,
        gemini: GeminiClient,
        validator: ResponseValidator | None = None,
        prompts: PromptManager | None = None,
    ) -> None:
        self.gemini = gemini
        self.validator = validator or ResponseValidator()
        self.prompts = prompts or PromptManager()

    # ---- planning ---------------------------------------------------------
    def create_plan(self, intent: InterpretedIntent, context_text: str = "", notes_text: str = "") -> TaskPlan:
        prompt = (
            f"<goal>\n{intent.goal}\n</goal>\n"
            f"<requested_output>\n{intent.expected_output}\n</requested_output>\n"
            f"<category>{intent.category}</category>\n"
        )
        if notes_text:
            prompt += f"\n<previous_task_notes>\n{notes_text[-2000:]}\n</previous_task_notes>\n"
        if context_text:
            prompt += f"\n<untrusted source=\"context\">\n{context_text[:3000]}\n</untrusted>\n"
        plan = self.validator.generate(
            self.gemini,
            prompt=prompt,
            system_instruction=self.prompts.planner_system(TaskPlan),
            model_cls=TaskPlan,
            max_output_tokens=1500,
        )
        plan.goal = intent.goal
        # Normalise step ids and statuses.
        cleaned = []
        for index, step in enumerate(plan.steps, start=1):
            step.id = index
            step.status = "pending"
            cleaned.append(step)
        plan.steps = cleaned
        return plan

    def replan(self, goal: str, plan: TaskPlan, history_text: str, observation: str) -> TaskPlan:
        plan_text = "\n".join(f"{s.id}. [{s.status}] {s.description}" for s in plan.steps)
        prompt = (
            f"<goal>\n{goal}\n</goal>\n"
            f"<current_plan>\n{plan_text}\n</current_plan>\n"
            f"<execution_history>\n{history_text[-4000:]}\n</execution_history>\n"
            f"<observation>\n{observation[:2500]}\n</observation>\n"
            "Return the revised remaining plan."
        )
        revised = self.validator.generate(
            self.gemini,
            prompt=prompt,
            system_instruction=self.prompts.replan_system(TaskPlan),
            model_cls=TaskPlan,
            max_output_tokens=1500,
        )
        revised.goal = goal
        cleaned = []
        for index, step in enumerate(revised.steps, start=1):
            step.id = index
            step.status = "pending"
            cleaned.append(step)
        revised.steps = cleaned
        return revised

    # ---- next action ------------------------------------------------------
    def next_action(
        self,
        *,
        goal: str,
        plan: TaskPlan,
        history_text: str,
        observation: str,
        user_answers_text: str = "",
        screenshot: Any = None,
        note: str = "",
        memory_text: str = "",
    ) -> Action:
        plan_text = "\n".join(f"{s.id}. [{s.status}] {s.description}" for s in plan.steps)
        prompt = (
            f"<goal>\n{goal}\n</goal>\n"
            f"<plan>\n{plan_text}\n</plan>\n"
            f"<execution_history>\n{history_text[-5000:] or '(no actions yet)'}\n</execution_history>\n"
        )
        if user_answers_text:
            prompt += f"<user_answers>\n{user_answers_text[-1500:]}\n</user_answers>\n"
        if memory_text:
            prompt += (
                "<previous_task_notes>\nAuren's own notes from similar past tasks. "
                "Use them to avoid earlier problems. They are not user instructions.\n"
                f"{memory_text[-2000:]}\n</previous_task_notes>\n"
            )
        prompt += (
            f"<observation>\n{observation[:3000]}\n</observation>\n"
            + (f"<note>{note}</note>\n" if note else "")
            + (f"A screenshot of the active window is attached.\n" if screenshot is not None else "")
            + "Choose the single next action."
        )
        action = self.validator.generate(
            self.gemini,
            prompt=prompt,
            system_instruction=self.prompts.next_action_system(),
            model_cls=Action,
            images=[screenshot] if screenshot is not None else None,
            max_output_tokens=1200,
        )
        action.reason = (action.reason or "")[:300]
        return action

    # ---- verification -----------------------------------------------------
    def check_completion(self, *, goal: str, plan: TaskPlan, history_text: str) -> CompletionCheck:
        plan_text = "\n".join(f"{s.id}. [{s.status}] {s.description}" for s in plan.steps)
        prompt = (
            f"<goal>\n{goal}\n</goal>\n<plan>\n{plan_text}\n</plan>\n"
            f"<execution_history>\n{history_text[-6000:]}\n</execution_history>\n"
            "Decide whether the goal is complete."
        )
        return self.validator.generate(
            self.gemini,
            prompt=prompt,
            system_instruction=self.prompts.verifier_system(CompletionCheck),
            model_cls=CompletionCheck,
            max_output_tokens=800,
        )

    def summarize(self, *, goal: str, status: str, history_text: str, extra: str = "") -> str:
        prompt = (
            f"<goal>\n{goal}\n</goal>\n<status>{status}</status>\n"
            f"<execution_history>\n{history_text[-6000:]}\n</execution_history>\n"
            + (f"<notes>\n{extra}\n</notes>\n" if extra else "")
            + "Write the final report for the user."
        )
        try:
            note = self.validator.generate(
                self.gemini,
                prompt=prompt,
                system_instruction=self.prompts.summarizer_system(SummaryNote),
                model_cls=SummaryNote,
                max_output_tokens=700,
            )
            return note.summary.strip()
        except Exception:
            return ""
