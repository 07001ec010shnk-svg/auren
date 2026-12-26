"""Task, plan and intent models."""
from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from models.actions import Action


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_now() -> str:
    return utc_now().isoformat(timespec="seconds")


class TaskStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    WAITING_USER = "waiting_user"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    STOPPED = "stopped"
    BLOCKED = "blocked"


class StepStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    BLOCKED = "blocked"
    SKIPPED = "skipped"


class InterpretedIntent(BaseModel):
    """Result of understanding the user's instruction."""

    model_config = ConfigDict(extra="forbid")

    goal: str
    summary: str = ""
    category: str = "general"
    needs_clarification: bool = False
    clarification_question: str = ""
    expected_output: str = ""
    involves_ui: bool = True


class PlannedStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    description: str
    expected_outcome: str = ""
    status: str = StepStatus.PENDING.value


class TaskPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    goal: str
    steps: list[PlannedStep] = Field(default_factory=list)
    needs_clarification: bool = False
    clarification_question: str = ""

    def next_pending(self) -> PlannedStep | None:
        for step in self.steps:
            if step.status == StepStatus.PENDING.value:
                return step
        return None


class StepRecord(BaseModel):
    step_no: int
    action: dict[str, Any] = Field(default_factory=dict)
    success: bool = False
    summary: str = ""
    risk: str = "green"
    verified: bool = True
    timestamp: str = Field(default_factory=iso_now)


class TaskRecord(BaseModel):
    id: int | None = None
    description: str
    goal: str = ""
    status: str = TaskStatus.PENDING.value
    summary: str = ""
    result: str = ""
    steps_total: int = 0
    steps_done: int = 0
    created_at: str = Field(default_factory=iso_now)
    finished_at: str = ""


class Clarification(BaseModel):
    question: str
    answer: str = ""


class CompletionCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    complete: bool
    confidence: str = "medium"
    missing: list[str] = Field(default_factory=list)
    summary: str = ""
