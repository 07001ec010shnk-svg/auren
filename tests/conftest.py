"""Shared fixtures and fakes for the Auren test suite."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Callable

import pytest

from agent.orchestrator import Orchestrator
from models.actions import Action, ActionResult, ActionType
from models.tasks import CompletionCheck, InterpretedIntent, PlannedStep, TaskPlan
from safety.approval_manager import ApprovalManager
from safety.emergency_stop import EMERGENCY_STOP
from safety.policy_engine import PolicyEngine
from storage.database import Database
from storage.history_manager import HistoryManager
from storage.settings_manager import SettingsManager


def action(type_name: str, target: str = "", **params: Any) -> Action:
    return Action(type=ActionType(type_name), target=target, params=params)


class FakeGemini:
    """Stand-in for GeminiClient. Returns queued replies and records calls."""

    def __init__(self, replies: list[str] | Callable[[str], str] | None = None):
        self.replies = replies if callable(replies) else list(replies or [])
        self.calls: list[dict[str, Any]] = []
        self.model = "fake-model"
        self.fallback_models: tuple[str, ...] = ()

    def generate_text(self, prompt: str, **kwargs: Any) -> str:
        self.calls.append({"prompt": prompt, **kwargs})
        if callable(self.replies):
            return self.replies(prompt)
        if not self.replies:
            raise AssertionError("FakeGemini has no queued reply")
        return self.replies.pop(0)


class FakeInterpreter:
    def __init__(self, goal: str = "Do the task", *, involves_ui: bool = False, category: str = "files",
                 needs_clarification: bool = False, clarification_question: str = "") -> None:
        self.goal = goal
        self.involves_ui = involves_ui
        self.category = category
        self.needs_clarification = needs_clarification
        self.clarification_question = clarification_question
        self.calls: list[str] = []

    def interpret(self, text: str) -> InterpretedIntent:
        self.calls.append(text)
        return InterpretedIntent(
            goal=self.goal,
            summary=f"Summary: {self.goal}",
            category=self.category,
            needs_clarification=self.needs_clarification,
            clarification_question=self.clarification_question,
            involves_ui=self.involves_ui,
        )


class FakePlanner:
    def __init__(self, actions: list[Any] | None = None, *, complete: bool = True):
        self.actions = list(actions or [])
        self.complete = complete
        self.replan_calls: list[str] = []
        self.next_action_calls = 0
        self.screenshots: list[Any] = []
        self.observations: list[str] = []
        self.notes: list[str] = []
        self.notes_text = ""
        self.plan: TaskPlan | None = None

    def create_plan(self, intent: InterpretedIntent, context_text: str = "", notes_text: str = "") -> TaskPlan:
        self.notes_text = notes_text
        self.plan = TaskPlan(
            goal=intent.goal,
            steps=[
                PlannedStep(id=1, description="First milestone", expected_outcome="First done"),
                PlannedStep(id=2, description="Second milestone", expected_outcome="Second done"),
            ],
        )
        return self.plan

    def next_action(self, **kwargs: Any) -> Action:
        self.next_action_calls += 1
        self.screenshots.append(kwargs.get("screenshot"))
        self.observations.append(kwargs.get("observation", ""))
        self.notes.append(kwargs.get("note", ""))
        if not self.actions:
            return action("finish", summary="Done.")
        nxt = self.actions.pop(0)
        if callable(nxt):
            return nxt(kwargs)
        return nxt

    def check_completion(self, **kwargs: Any) -> CompletionCheck:
        return CompletionCheck(
            complete=self.complete,
            confidence="high" if self.complete else "low",
            missing=[] if self.complete else ["a missing item"],
            summary="The goal is complete." if self.complete else "The goal is not complete yet.",
        )

    def summarize(self, **kwargs: Any) -> str:
        return "Final summary: task done."

    def replan(self, goal: str, plan: TaskPlan, history_text: str, observation: str) -> TaskPlan:
        self.replan_calls.append(observation)
        return plan


class RecordingEngine:
    """Execution engine test double. Records actions and returns scripted results."""

    def __init__(self, responder: Callable[[Action], Any] | None = None):
        self.responder = responder
        self.calls: list[Action] = []

    def execute(self, action: Action) -> ActionResult:
        self.calls.append(action)
        if self.responder is not None:
            out = self.responder(action)
            if isinstance(out, ActionResult):
                return out
        return ActionResult(success=True, message=f"Ran {action.type.value}.")


class FakeWhatsApp:
    def __init__(self, response: dict[str, Any] | None = None):
        self.sent: list[tuple[str, str]] = []
        self.response = response

    def send(self, contact: str, message: str) -> dict[str, Any]:
        self.sent.append((contact, message))
        if self.response is not None:
            return dict(self.response)
        return {
            "ok": True,
            "verified": True,
            "recipient": contact,
            "message": f"WhatsApp message sent to {contact}.",
        }

    def find_contacts(self, contact: str) -> dict[str, Any]:
        return {"ok": True, "mode": "web", "contacts": [{"name": contact, "detail": ""}]}


@pytest.fixture(autouse=True)
def _reset_emergency_stop():
    EMERGENCY_STOP.clear()
    yield
    EMERGENCY_STOP.clear()


@pytest.fixture
def env(tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db = Database(tmp_path / "auren-test.db")
    config = SimpleNamespace(
        gemini_api_key="test-key",
        gemini_model="test-model",
        gemini_fallback_models=(),
        timeout_seconds=5,
        max_retries=0,
        max_output_tokens=1024,
        agent_max_steps=15,
        agent_max_consecutive_failures=3,
        approval_ttl_seconds=30,
        history_retention_days=30,
        data_dir=data_dir,
    )
    settings = SettingsManager(db)
    history = HistoryManager(db, retention_days=30)
    policy = PolicyEngine(
        approval_manager=ApprovalManager(ttl_seconds=config.approval_ttl_seconds),
        emergency_stop=EMERGENCY_STOP,
        settings=settings,
    )
    yield SimpleNamespace(
        tmp_path=tmp_path,
        data_dir=data_dir,
        db=db,
        config=config,
        settings=settings,
        history=history,
        policy=policy,
    )
    db.close()


def make_orchestrator(
    env,
    planner: FakePlanner | None = None,
    *,
    interpreter: FakeInterpreter | None = None,
    engine: Any = None,
    policy: PolicyEngine | None = None,
    consent_handler: Callable[[dict], bool] | None = None,
    **kwargs: Any,
) -> Orchestrator:
    return Orchestrator(
        config=env.config,
        history=env.history,
        settings=env.settings,
        engine=engine if engine is not None else RecordingEngine(),
        policy=policy if policy is not None else env.policy,
        interpreter=interpreter if interpreter is not None else FakeInterpreter(),
        planner=planner if planner is not None else FakePlanner(),
        consent_handler=consent_handler,
        emergency_stop=EMERGENCY_STOP,
        **kwargs,
    )


def collect_events(orch: Orchestrator) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    orch.subscribe(events.append)
    return events


def event_kinds(events: list[dict[str, Any]]) -> list[str]:
    return [e.get("kind", "") for e in events]
