"""In-memory state for one running task."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from models.actions import Action, ActionResult
from models.approvals import ApprovalRequest, RiskLevel
from models.tasks import Clarification, TaskPlan


@dataclass
class StepEntry:
    step_no: int
    action: Action
    success: bool
    summary: str
    risk: str = RiskLevel.GREEN.value
    verified: bool = True
    note: str = ""
    timestamp: float = field(default_factory=time.time)


class TaskContext:
    def __init__(self, task_id: int, description: str, max_steps: int = 40) -> None:
        self.task_id = task_id
        self.description = description
        self.goal = ""
        self.category = "general"
        self.involves_ui = True
        self.plan: TaskPlan | None = None
        self.history: list[StepEntry] = []
        self.signature_counts: dict[str, int] = {}
        self.consecutive_failures = 0
        self.max_steps = max(1, int(max_steps))
        self.clarifications: list[Clarification] = []
        self.approvals: list[ApprovalRequest] = []
        self.finish_attempts = 0
        self.replans = 0
        self.ask_user_count = 0
        self.started_at = time.monotonic()
        self.last_action: Action | None = None
        self.last_action_ok: bool | None = None
        self.last_error: str = ""

    # ---- history ----------------------------------------------------------
    def record(
        self,
        action: Action,
        result: ActionResult,
        *,
        verified: bool,
        risk: RiskLevel,
        note: str = "",
    ) -> StepEntry:
        step_no = len(self.history) + 1
        signature = action.signature()
        self.signature_counts[signature] = self.signature_counts.get(signature, 0) + 1
        summary = result.summary()
        entry = StepEntry(
            step_no=step_no,
            action=action,
            success=bool(result.success),
            summary=summary,
            risk=risk.value if hasattr(risk, "value") else str(risk),
            verified=bool(verified),
            note=note,
        )
        self.history.append(entry)
        self.last_action = action
        self.last_action_ok = bool(result.success)
        if result.success:
            self.consecutive_failures = 0
            if self.plan is not None:
                pending = self.plan.next_pending()
                if pending is not None:
                    pending.status = "done"
        else:
            self.consecutive_failures += 1
            self.last_error = result.error or result.message or "Action failed."
        return entry

    def record_user_answer(self, action: Action, question: str, answer: str) -> StepEntry:
        step_no = len(self.history) + 1
        entry = StepEntry(
            step_no=step_no,
            action=action,
            success=True,
            summary=f"Asked the user: {question[:200]} | User answered: {answer[:300]}",
            risk="green",
            verified=True,
        )
        self.history.append(entry)
        self.last_action = action
        self.last_action_ok = True
        self.consecutive_failures = 0
        return entry

    def history_text(self, limit: int = 6000, max_entries: int = 24) -> str:
        if not self.history:
            return ""
        lines: list[str] = []
        for entry in self.history[-max_entries:]:
            status = "OK" if entry.success else "FAILED"
            verified = "verified" if entry.verified else "unverified"
            line = f"{entry.step_no}. {entry.action.describe()} -> {status} ({entry.risk}, {verified}): {entry.summary}"
            if entry.note:
                line += f" [{entry.note}]"
            lines.append(line)
        text = "\n".join(lines)
        return text if len(text) <= limit else text[-limit:]

    def answers_text(self, limit: int = 1500) -> str:
        lines = [f"Q: {c.question[:300]}\nA: {c.answer[:500]}" for c in self.clarifications]
        text = "\n".join(lines)
        return text if len(text) <= limit else text[-limit:]

    @property
    def steps_used(self) -> int:
        return len(self.history)

    def elapsed(self) -> float:
        return time.monotonic() - self.started_at
