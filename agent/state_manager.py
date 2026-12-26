"""Persist task state, steps and approval records through the HistoryManager."""
from __future__ import annotations

from typing import Any

from models.actions import Action, ActionResult
from models.approvals import ApprovalRequest, ApprovalStatus
from models.tasks import TaskStatus
from storage.history_manager import HistoryManager


class StateManager:
    def __init__(self, history: HistoryManager) -> None:
        self.history = history

    def start_task(self, description: str) -> int:
        try:
            self.history.apply_retention()
        except Exception:
            pass
        return self.history.create_task(description)

    def set_goal(self, task_id: int, goal: str, steps_total: int = 0) -> None:
        self.history.update_task(task_id, goal=goal, steps_total=steps_total)

    def set_status(self, task_id: int, status: TaskStatus | str) -> None:
        value = status.value if isinstance(status, TaskStatus) else str(status)
        self.history.update_task(task_id, status=value)

    def set_plan(self, task_id: int, goal: str, steps_total: int) -> None:
        self.history.update_task(task_id, goal=goal, steps_total=steps_total)

    def record_step(
        self,
        task_id: int,
        *,
        step_no: int,
        action: Action,
        result: ActionResult,
        verified: bool,
        risk: str,
    ) -> None:
        self.history.add_step(
            task_id,
            step_no=step_no,
            action_type=action.type.value,
            description=action.describe(),
            risk=risk,
            success=bool(result.success),
            verified=bool(verified),
            summary=result.summary(),
        )
        row = self.history.db.query_one(
            "SELECT COUNT(*) AS n FROM steps WHERE task_id = ? AND success = 1", (task_id,)
        )
        self.history.update_task(task_id, steps_done=int(row["n"]) if row else 0)

    def record_approval(self, request: ApprovalRequest) -> None:
        try:
            self.history.add_approval(request)
        except Exception:
            pass

    def update_approval(self, approval_id: str, status: ApprovalStatus | str) -> None:
        value = status.value if isinstance(status, ApprovalStatus) else str(status)
        try:
            self.history.update_approval_status(approval_id, value)
        except Exception:
            pass

    def finish(self, task_id: int, status: TaskStatus | str, summary: str = "", result: str = "") -> dict[str, Any]:
        value = status.value if isinstance(status, TaskStatus) else str(status)
        self.history.finish_task(task_id, value, summary=summary, result=result)
        return self.history.get_task(task_id) or {}
