"""Task history: create/update tasks, steps, approvals; search, export, delete."""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from models.tasks import TaskRecord, iso_now
from storage.database import Database

_SECRET_PATTERNS = (
    re.compile(r"(?:AIza|AQ\.)[A-Za-z0-9_\-\.]{12,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b"),
    re.compile(r"\bcfut_[A-Za-z0-9]{16,}\b"),
)


def sanitize_text(text: str, limit: int = 800) -> str:
    """Remove anything that looks like a secret and cap the length."""
    text = str(text or "")
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("[redacted]", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 3] + "..."


class HistoryManager:
    def __init__(self, db: Database, retention_days: int = 30) -> None:
        self.db = db
        self.retention_days = retention_days

    # ---- tasks ------------------------------------------------------------
    def create_task(self, description: str, goal: str = "") -> int:
        cur = self.db.execute(
            "INSERT INTO tasks(description, goal, status, created_at) VALUES (?, ?, 'pending', ?)",
            (sanitize_text(description, 4000), sanitize_text(goal, 2000), iso_now()),
        )
        return int(cur.lastrowid)

    def update_task(self, task_id: int, **fields: Any) -> None:
        allowed = {"goal", "status", "summary", "result", "steps_total", "steps_done", "finished_at"}
        data = {k: v for k, v in fields.items() if k in allowed}
        if not data:
            return
        for text_key in ("goal", "summary", "result"):
            if text_key in data:
                data[text_key] = sanitize_text(data[text_key], 4000)
        assignments = ", ".join(f"{k} = ?" for k in data)
        self.db.execute(f"UPDATE tasks SET {assignments} WHERE id = ?", (*data.values(), task_id))

    def finish_task(self, task_id: int, status: str, summary: str = "", result: str = "") -> None:
        self.update_task(task_id, status=status, summary=summary, result=result, finished_at=iso_now())

    def close_stale_tasks(self) -> int:
        """Close tasks that were still open when Auren was last closed."""
        cur = self.db.execute(
            "UPDATE tasks SET status = 'stopped', summary = ?, finished_at = ? "
            "WHERE status IN ('pending', 'running', 'paused', 'waiting_approval', 'waiting_user')",
            ("Auren was closed before this task finished. Start a new task or retry it.", iso_now()),
        )
        return int(cur.rowcount or 0)

    def get_task(self, task_id: int) -> dict[str, Any] | None:
        task = self.db.query_one("SELECT * FROM tasks WHERE id = ?", (task_id,))
        if task is None:
            return None
        task["steps"] = self.db.query("SELECT * FROM steps WHERE task_id = ? ORDER BY step_no, id", (task_id,))
        task["approvals"] = self.db.query("SELECT * FROM approvals WHERE task_id = ? ORDER BY created_at", (task_id,))
        return task

    def list_tasks(self, query: str = "", limit: int = 100) -> list[TaskRecord]:
        if query.strip():
            like = f"%{query.strip()}%"
            rows = self.db.query(
                "SELECT * FROM tasks WHERE description LIKE ? OR goal LIKE ? OR summary LIKE ? "
                "ORDER BY id DESC LIMIT ?",
                (like, like, like, limit),
            )
        else:
            rows = self.db.query("SELECT * FROM tasks ORDER BY id DESC LIMIT ?", (limit,))
        return [
            TaskRecord(
                id=r["id"],
                description=r["description"],
                goal=r.get("goal") or "",
                status=r["status"],
                summary=r.get("summary") or "",
                result=r.get("result") or "",
                steps_total=r.get("steps_total") or 0,
                steps_done=r.get("steps_done") or 0,
                created_at=r["created_at"],
                finished_at=r.get("finished_at") or "",
            )
            for r in rows
        ]

    def delete_task(self, task_id: int) -> bool:
        self.db.execute("DELETE FROM steps WHERE task_id = ?", (task_id,))
        self.db.execute("DELETE FROM approvals WHERE task_id = ?", (task_id,))
        cur = self.db.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
        return cur.rowcount > 0

    def clear_history(self) -> int:
        cur = self.db.execute("DELETE FROM tasks")
        self.db.execute("DELETE FROM steps")
        self.db.execute("DELETE FROM approvals")
        return cur.rowcount

    def apply_retention(self) -> int:
        if self.retention_days <= 0:
            return 0
        cutoff = (datetime.now(timezone.utc) - timedelta(days=self.retention_days)).isoformat(timespec="seconds")
        rows = self.db.query(
            "SELECT id FROM tasks WHERE created_at < ? AND status NOT IN ('running', 'waiting_approval', 'waiting_user', 'paused')",
            (cutoff,),
        )
        removed = 0
        for row in rows:
            if self.delete_task(row["id"]):
                removed += 1
        return removed

    # ---- steps ------------------------------------------------------------
    def add_step(
        self,
        task_id: int,
        *,
        step_no: int,
        action_type: str,
        description: str,
        risk: str,
        success: bool,
        verified: bool,
        summary: str,
    ) -> int:
        cur = self.db.execute(
            "INSERT INTO steps(task_id, step_no, action_type, description, risk, success, verified, summary, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                task_id,
                step_no,
                action_type,
                sanitize_text(description, 300),
                risk,
                1 if success else 0,
                1 if verified else 0,
                sanitize_text(summary, 600),
                iso_now(),
            ),
        )
        return int(cur.lastrowid)

    # ---- approvals --------------------------------------------------------
    def add_approval(self, request: Any) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO approvals(id, task_id, risk, title, recipient, destination, content, "
            "consequences, signature, status, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                request.id,
                request.task_id,
                request.risk.value if hasattr(request.risk, "value") else str(request.risk),
                sanitize_text(request.title, 200),
                sanitize_text(request.recipient, 200),
                sanitize_text(request.destination, 300),
                sanitize_text(request.content, 1000),
                sanitize_text(request.consequences, 400),
                request.signature,
                request.status.value if hasattr(request.status, "value") else str(request.status),
                request.created_at,
                request.expires_at,
            ),
        )

    def update_approval_status(self, approval_id: str, status: str) -> None:
        self.db.execute(
            "UPDATE approvals SET status = ?, decided_at = ? WHERE id = ?",
            (status, time.time(), approval_id),
        )

    # ---- export -----------------------------------------------------------
    def export_json(self, task_ids: list[int] | None = None) -> str:
        if task_ids:
            tasks = [t for t in (self.get_task(i) for i in task_ids) if t]
        else:
            tasks = [self.get_task(r["id"]) for r in self.db.query("SELECT id FROM tasks ORDER BY id DESC")]
        clean = []
        for task in tasks:
            if not task:
                continue
            clean.append(
                {
                    "id": task["id"],
                    "description": task["description"],
                    "goal": task.get("goal", ""),
                    "status": task["status"],
                    "summary": task.get("summary", ""),
                    "created_at": task["created_at"],
                    "finished_at": task.get("finished_at", ""),
                    "steps": [
                        {
                            "step_no": s["step_no"],
                            "action_type": s["action_type"],
                            "description": s["description"],
                            "risk": s["risk"],
                            "success": bool(s["success"]),
                            "verified": bool(s["verified"]),
                            "summary": s["summary"],
                            "created_at": s["created_at"],
                        }
                        for s in task.get("steps", [])
                    ],
                }
            )
        return json.dumps({"app": "Auren", "exported_at": iso_now(), "tasks": clean}, indent=2, ensure_ascii=False)
