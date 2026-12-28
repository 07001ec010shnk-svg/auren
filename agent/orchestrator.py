"""Auren's task orchestrator: Understand -> Plan -> Observe -> Execute -> Verify.

The orchestrator runs the dynamic loop. Every action from Gemini is checked
by the local policy engine. Consequential actions wait for explicit approval.
The permanent payment blocker and emergency stop are always enforced here too.
"""
from __future__ import annotations

import json
import logging
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from agent.execution_engine import ExecutionEngine
from agent.progress_guard import ProgressGuard
from agent.quick_commands import match_quick_command
from agent.recovery_manager import RecoveryAction, RecoveryManager
from agent.state_manager import StateManager
from agent.task_context import StepEntry, TaskContext
from agent.verifier import Verifier
from ai.gemini_client import GeminiClient, GeminiError
from ai.response_validator import ResponseValidationError
from ai.task_interpreter import TaskInterpreter
from ai.task_planner import TaskPlanner
from computer import code_workspace
from computer import documents
from computer import window_manager as wm
from computer.screen_capture import ScreenCapturer
from models.actions import Action, ActionResult, ActionType
from models.approvals import ApprovalRequest, ApprovalStatus, PolicyDecision, RiskLevel
from models.tasks import Clarification, TaskStatus
from safety.emergency_stop import EMERGENCY_STOP, EmergencyStop
from safety.policy_engine import PolicyEngine
from storage.history_manager import HistoryManager
from storage.playbooks import describe_steps
from storage.settings_manager import SettingsManager
from storage.task_memory import TaskMemory

log = logging.getLogger(__name__)

# Actions after which a fresh screenshot helps Gemini choose the next step.
VISUAL_ACTIONS = {
    ActionType.OPEN_APP,
    ActionType.FOCUS_WINDOW,
    ActionType.UI_CLICK,
    ActionType.CLICK,
    ActionType.TYPE_TEXT,
    ActionType.PRESS_KEYS,
    ActionType.SCROLL,
    ActionType.BROWSER_CLICK,
    ActionType.BROWSER_FILL,
    ActionType.BROWSER_NAVIGATE,
    ActionType.OPEN_URL,
    ActionType.WHATSAPP_SEND,
    ActionType.EMAIL_SEND,
    ActionType.SCREENSHOT,
}


class Orchestrator:
    def __init__(
        self,
        *,
        config: Any,
        history: HistoryManager,
        settings: SettingsManager | None,
        engine: ExecutionEngine,
        policy: PolicyEngine,
        interpreter: Any = None,
        planner: Any = None,
        interpreter_factory: Callable[[], Any] | None = None,
        planner_factory: Callable[[], Any] | None = None,
        verifier: Verifier | None = None,
        recovery: RecoveryManager | None = None,
        capturer: ScreenCapturer | None = None,
        emergency_stop: EmergencyStop | None = None,
        consent_timeout: float = 180.0,
        approval_handler: Callable[[ApprovalRequest], bool] | None = None,
        question_handler: Callable[[str], str | None] | None = None,
        consent_handler: Callable[[dict], bool] | None = None,
        memory: TaskMemory | None = None,
        activity: Any = None,
    ) -> None:
        self.config = config
        self.history = history
        self.settings = settings
        self.engine = engine
        self.policy = policy
        self.state = StateManager(history)
        self._interpreter = interpreter
        self._planner = planner
        self._interpreter_factory = interpreter_factory
        self._planner_factory = planner_factory
        self.verifier = verifier or Verifier()
        self.recovery = recovery or RecoveryManager(getattr(config, "agent_max_consecutive_failures", 3))
        self.capturer = capturer or ScreenCapturer()
        self.emergency_stop = emergency_stop or EMERGENCY_STOP
        self.consent_timeout = consent_timeout
        if memory is not None:
            self.memory = memory
        else:
            data_dir = getattr(config, "data_dir", None)
            self.memory = TaskMemory(Path(data_dir) / "task_memory.json") if data_dir else None

        # Optional synchronous handlers (used by tests and simple hosts).
        self._approval_handler = approval_handler
        self._question_handler = question_handler
        self._consent_handler = consent_handler
        # Optional real-user input monitor (pauses Auren when the user takes over).
        self.activity = activity

        # Asynchronous UI hand-off.
        self._sinks: list[Callable[[dict], None]] = []
        self._lock = threading.RLock()
        self._running = False
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._resume_event = threading.Event()
        self._pending_approvals: dict[str, dict[str, Any]] = {}
        self._pending_consents: dict[str, dict[str, Any]] = {}
        self._pending_questions: list[dict[str, Any]] = []
        # True after the user chose "Allow for this task". Reset for each task.
        self._screenshot_allow_all = False

    # ---- events -----------------------------------------------------------
    def subscribe(self, callback: Callable[[dict], None]) -> None:
        with self._lock:
            self._sinks.append(callback)

    def _emit(self, kind: str, **payload: Any) -> None:
        event = {"kind": kind, **payload}
        with self._lock:
            sinks = list(self._sinks)
        for sink in sinks:
            try:
                sink(event)
            except Exception:
                log.exception("Event sink failed for %s", kind)

    # ---- brain ------------------------------------------------------------
    def _build_client(self):
        """Gemini client with fallback providers (OpenRouter, Cloudflare, ...)."""
        from ai.provider_factory import build_ai_client

        return build_ai_client(self.config)

    def reset_brain(self) -> None:
        """Drop cached AI components so the next task uses the current config."""
        self._interpreter = None
        self._planner = None

    def _ensure_brain(self) -> None:
        if self._interpreter is not None and self._planner is not None:
            return
        if self._interpreter is None:
            if self._interpreter_factory is not None:
                self._interpreter = self._interpreter_factory()
            else:
                client = self._build_client()
                self._interpreter = TaskInterpreter(client)
                if self._planner is None:
                    self._planner = TaskPlanner(client)
        if self._planner is None:
            if self._planner_factory is not None:
                self._planner = self._planner_factory()
            else:
                self._planner = TaskPlanner(self._build_client())

    # ---- public control ---------------------------------------------------
    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def is_paused(self) -> bool:
        return self._pause_event.is_set()

    def _begin_watch_user(self) -> None:
        """Install the user input watcher only while a task runs."""
        start = getattr(self.activity, "start", None)
        if callable(start):
            try:
                start()
            except Exception:
                log.debug("Could not start the user activity monitor", exc_info=True)

    def _end_watch_user(self) -> None:
        stop = getattr(self.activity, "stop", None)
        if callable(stop):
            try:
                stop()
            except Exception:
                log.debug("Could not stop the user activity monitor", exc_info=True)

    def _reset_controls(self) -> None:
        self._stop_event.clear()
        self._pause_event.clear()
        self._resume_event.clear()
        self._screenshot_allow_all = False
        if self.activity is not None:
            try:
                self.activity.reset()
            except Exception:
                pass
        self._begin_watch_user()
        with self._lock:
            self._pending_approvals.clear()
            self._pending_consents.clear()
            self._pending_questions.clear()

    def start_task(self, text: str) -> int:
        """Start a task in a background thread. Returns the task id."""
        text = (text or "").strip()
        if not text:
            raise ValueError("The task description is empty.")
        with self._lock:
            if self._running:
                raise RuntimeError("Auren is already running a task. Stop it first.")
            self._running = True
        self._reset_controls()
        task_id = self.state.start_task(text)

        def _runner() -> None:
            ctx = TaskContext(task_id=task_id, description=text, max_steps=int(getattr(self.config, "agent_max_steps", 40)))
            try:
                self._run(ctx, text)
            except Exception as exc:  # last-resort safety net
                log.exception("Task %s crashed", task_id)
                try:
                    self._finish(ctx, TaskStatus.FAILED, f"Auren hit an unexpected error: {exc}")
                except Exception:
                    pass
            finally:
                self._end_watch_user()
                with self._lock:
                    self._running = False
                    self._thread = None

        self._thread = threading.Thread(target=_runner, name=f"AurenTask-{task_id}", daemon=True)
        self._thread.start()
        return task_id

    def run_task(self, text: str) -> dict[str, Any]:
        """Run a task in the calling thread and return the final result."""
        text = (text or "").strip()
        if not text:
            return {"task_id": None, "status": TaskStatus.FAILED.value, "summary": "The task description is empty."}
        with self._lock:
            if self._running:
                return {"task_id": None, "status": TaskStatus.FAILED.value, "summary": "Auren is already running a task."}
            self._running = True
        self._reset_controls()
        task_id = self.state.start_task(text)
        ctx = TaskContext(task_id=task_id, description=text, max_steps=int(getattr(self.config, "agent_max_steps", 40)))
        try:
            return self._run(ctx, text)
        except Exception as exc:
            log.exception("Task %s crashed", task_id)
            return self._finish(ctx, TaskStatus.FAILED, f"Auren hit an unexpected error: {exc}")
        finally:
            self._end_watch_user()
            with self._lock:
                self._running = False
                self._pending_approvals.clear()
                self._pending_consents.clear()
                self._pending_questions.clear()

    def stop_task(self) -> None:
        self._stop_event.set()
        self.policy.approvals.invalidate_all()
        with self._lock:
            gates = list(self._pending_approvals.values()) + list(self._pending_consents.values()) + list(self._pending_questions)
        for gate in gates:
            gate["approved"] = False
            gate["cancelled"] = True
            gate["event"].set()

    def pause(self) -> None:
        if self._running:
            self._pause_event.set()
            self._resume_event.clear()

    def resume(self) -> None:
        self._pause_event.clear()
        self._resume_event.set()

    def emergency_stop_now(self, reason: str = "Emergency stop") -> None:
        self.emergency_stop.trigger(reason)
        self.stop_task()
        self._emit("emergency_stop", reason=reason, active=True)

    def clear_emergency(self) -> None:
        self.emergency_stop.clear()
        self.policy.approvals.invalidate_all()
        self._emit("emergency_stop", reason="", active=False)

    # ---- responses from the UI -------------------------------------------
    def submit_approval(self, approval_id: str, approved: bool) -> bool:
        with self._lock:
            gate = self._pending_approvals.get(approval_id)
            if gate is None:
                return False
        request = self.policy.approvals.get(approval_id)
        ok = False
        if approved and request is not None:
            ok = self.policy.approvals.approve(approval_id, request.signature)
        elif request is not None:
            ok = self.policy.approvals.deny(approval_id)
        gate["approved"] = bool(approved and ok)
        gate["event"].set()
        return ok

    def submit_screenshot_consent(self, request_id: str, approved: bool, allow_for_task: bool = False) -> bool:
        with self._lock:
            gate = self._pending_consents.get(request_id)
            if gate is None:
                return False
            gate["approved"] = bool(approved)
            gate["allow_for_task"] = bool(allow_for_task)
            gate["event"].set()
            return True

    def submit_user_reply(self, text: str) -> bool:
        with self._lock:
            if not self._pending_questions:
                return False
            gate = self._pending_questions.pop(0)
        gate["answer"] = str(text or "")
        gate["event"].set()
        return True

    # ---- waits ------------------------------------------------------------
    def _interrupted(self) -> bool:
        return self._stop_event.is_set() or self.emergency_stop.is_stopped()

    def _wait_for(self, event: threading.Event, timeout: float | None = None) -> bool:
        """Wait for a user response. Returns False on stop/emergency/timeout."""
        deadline = time.monotonic() + timeout if timeout is not None else None
        while True:
            if self._interrupted():
                return False
            if event.wait(0.1):
                return True
            if deadline is not None and time.monotonic() >= deadline:
                return event.is_set()

    def _wait_if_paused(self, ctx: TaskContext) -> bool:
        """Block while paused. Returns False if the task was stopped."""
        if not self._pause_event.is_set():
            return not self._interrupted()
        self.state.set_status(ctx.task_id, TaskStatus.PAUSED)
        self._emit("status", task_id=ctx.task_id, status=TaskStatus.PAUSED.value, message="Task paused.")
        while self._pause_event.is_set():
            if self._interrupted():
                return False
            self._resume_event.wait(0.1)
        self.state.set_status(ctx.task_id, TaskStatus.RUNNING)
        self._emit("status", task_id=ctx.task_id, status=TaskStatus.RUNNING.value, message="Task resumed.")
        return not self._interrupted()

    def _set_status(self, ctx: TaskContext, status: TaskStatus, message: str = "") -> None:
        self.state.set_status(ctx.task_id, status)
        self._emit("status", task_id=ctx.task_id, status=status.value, message=message)

    def _finish(self, ctx: TaskContext, status: TaskStatus, summary: str, result: str = "") -> dict[str, Any]:
        summary = (summary or "").strip() or "Task finished."
        task = self.state.finish(ctx.task_id, status, summary=summary, result=result)
        self._save_task_notes(ctx, status, summary)
        self._emit("status", task_id=ctx.task_id, status=status.value, message=summary[:300])
        self._emit("finished", task_id=ctx.task_id, status=status.value, summary=summary, task=task)
        return {"task_id": ctx.task_id, "status": status.value, "summary": summary}

    def _save_task_notes(self, ctx: TaskContext, status: TaskStatus, summary: str) -> None:
        """Keep a backup of the steps and issues for later similar tasks."""
        if self.memory is None:
            return
        steps = [
            {
                "step_no": entry.step_no,
                "action": entry.action.describe(),
                "ok": entry.success,
                "summary": entry.summary,
            }
            for entry in ctx.history
        ]
        issues = [f"Step {entry.step_no} failed: {entry.summary}" for entry in ctx.history if not entry.success]
        try:
            self.memory.record(
                task_id=ctx.task_id,
                description=ctx.description,
                goal=ctx.goal,
                status=status.value,
                summary=summary,
                steps=steps,
                issues=issues,
            )
        except Exception:
            log.debug("Saving the task notes failed", exc_info=True)

    # ---- named browser check ---------------------------------------------
    _FIREFOX_NAMES = ("firefox", "mozilla firefox", "firefox browser")
    _BROWSER_ACTIONS = {
        ActionType.BROWSER_SEARCH,
        ActionType.BROWSER_NAVIGATE,
        ActionType.BROWSER_READ,
        ActionType.BROWSER_CLICK,
        ActionType.BROWSER_FILL,
        ActionType.OPEN_URL,
    }
    _CRAWL_ACTIONS = {ActionType.CRAWL_PAGE, ActionType.CRAWL_SITE}
    _CHROME_NAMES = {"chrome", "google chrome", "chrome browser", "edge", "microsoft edge", "ms edge", "msedge"}

    @classmethod
    def _asks_for_firefox(cls, text: str) -> bool:
        lowered = (text or "").lower()
        return any(name in lowered for name in cls._FIREFOX_NAMES)

    @classmethod
    def _browser_mismatch(cls, action: Action, firefox_requested: bool) -> str:
        """Stop Auren from opening its Chrome window when the user asked for Firefox."""
        if not firefox_requested:
            return ""
        if action.type in cls._BROWSER_ACTIONS:
            return (
                "The user asked for Firefox. The browser_* actions and open_url open Auren's own browser window, not Firefox. "
                "Use open_app with target 'Firefox' and params {\"url\": \"<https://...>\"} to open a page in a new tab of Firefox, "
                "then type_text, press_keys or ui_click inside Firefox."
            )
        if action.type in cls._CRAWL_ACTIONS:
            return (
                "The user asked for Firefox. Do not read pages with crawl_page or crawl_site for this task. "
                "Use open_app with target 'Firefox' and params {\"url\": \"<https://...>\"} to open a page in Firefox."
            )
        if action.type == ActionType.OPEN_APP:
            target = (action.target or str(action.params.get("app") or "")).strip().lower()
            if target in cls._CHROME_NAMES:
                return (
                    f"The user asked for Firefox, not {target}. Use open_app with target 'Firefox'."
                )
        return ""

    # ---- user interaction during a task ----------------------------------
    def _ask_user(self, ctx: TaskContext, question: str) -> str | None:
        question = (question or "").strip() or "Please give me more details."
        ctx.ask_user_count += 1
        self._set_status(ctx, TaskStatus.WAITING_USER)
        if self._question_handler is not None:
            try:
                answer = self._question_handler(question)
            except Exception:
                answer = None
            if self._interrupted() or answer is None:
                return None
            self._set_status(ctx, TaskStatus.RUNNING)
            return str(answer)
        gate: dict[str, Any] = {"event": threading.Event(), "answer": None, "approved": False, "cancelled": False}
        with self._lock:
            self._pending_questions.append(gate)
        self._emit("question", task_id=ctx.task_id, question=question)
        signaled = self._wait_for(gate["event"], timeout=None)
        if not signaled or self._interrupted() or gate.get("answer") is None:
            return None
        self._set_status(ctx, TaskStatus.RUNNING)
        return str(gate["answer"])

    def _is_auren_window(self, info: wm.WindowInfo) -> bool:
        title = (info.title or "").strip()
        if not title.startswith("Auren"):
            return False
        process = (info.process_name or "").lower()
        if process == "auren.exe":
            return True
        try:
            exe = Path(sys.executable).name.lower()
        except Exception:
            exe = ""
        return "Universal AI Computer Operator" in title and process in {exe, "python.exe", "pythonw.exe"}

    def _request_screenshot_consent(self, ctx: TaskContext, window: wm.WindowInfo, image: Any, reason: str) -> bool:
        request = {
            "request_id": uuid.uuid4().hex,
            "task_id": ctx.task_id,
            "hwnd": window.hwnd,
            "title": window.title,
            "reason": reason,
            "image": image,
        }
        if self._interrupted():
            return False
        if self._screenshot_allow_all:
            return True
        if self._consent_handler is not None:
            try:
                return bool(self._consent_handler(request))
            except Exception:
                return False
        request_id = request.pop("request_id")
        gate: dict[str, Any] = {"event": threading.Event(), "approved": False, "allow_for_task": False, "cancelled": False}
        with self._lock:
            self._pending_consents[request_id] = gate
        self._emit("screenshot_consent_required", request_id=request_id, **request)
        signaled = self._wait_for(gate["event"], timeout=self.consent_timeout)
        with self._lock:
            self._pending_consents.pop(request_id, None)
        approved = bool(gate.get("approved")) if signaled else False
        allow_for_task = bool(gate.get("allow_for_task")) if approved else False
        if allow_for_task:
            self._screenshot_allow_all = True
        self._emit(
            "screenshot_consent_resolved",
            task_id=ctx.task_id,
            request_id=request_id,
            approved=approved,
            allow_for_task=allow_for_task,
            expired=not signaled,
        )
        return approved

    # ---- observation ------------------------------------------------------
    @staticmethod
    def _now_text() -> str:
        now = datetime.now()
        return f"Current date and time: {now.strftime('%A, %d %B %Y, %H:%M')}"

    def _observe(self, ctx: TaskContext, want_visual: bool) -> tuple[str, Any]:
        parts: list[str] = [self._now_text()]
        store = getattr(self.engine, "playbooks", None)
        if store is not None:
            try:
                names = store.names()
            except Exception:
                names = []
            if names:
                parts.append("Saved playbooks (use run_playbook with the name): " + ", ".join(names[:20]))
        active = wm.get_active_window()
        if active is not None:
            parts.append(
                f"Active window: '{active.title[:80]}' (process {active.process_name}, {active.width}x{active.height})"
            )
        else:
            parts.append("Active window: unknown")
        windows = wm.enumerate_windows()
        titles = "; ".join(f"'{w.title[:40]}'" for w in windows[:12])
        parts.append(f"Open windows: {titles or 'none'}")
        screenshot = None
        if want_visual and ctx.involves_ui:
            target = active if active is not None and not self._is_auren_window(active) else None
            if target is None:
                others = [w for w in windows if not self._is_auren_window(w)]
                target = others[0] if others else None
            if target is not None:
                try:
                    image = self.capturer.capture_window(target.hwnd)
                except Exception as exc:
                    parts.append(f"No screenshot available: {exc}")
                else:
                    approved = self._request_screenshot_consent(
                        ctx,
                        target,
                        image,
                        "Auren needs to see the current window to choose the next step.",
                    )
                    if approved:
                        screenshot = image
                        parts.append(f"The attached screenshot shows the window '{target.title[:60]}'.")
                    else:
                        parts.append("The user did not allow sending a screenshot. Continue with text information only.")
        return "\n".join(parts), screenshot

    # ---- approvals --------------------------------------------------------
    def _approval_details(self, action: Action, decision: PolicyDecision) -> dict[str, str]:
        p = action.params
        if action.type == ActionType.RUN_PLAYBOOK:
            name = str(p.get("name") or action.target or "").strip()
            steps_text = ""
            store = getattr(self.engine, "playbooks", None)
            if store is not None:
                try:
                    book = store.get(name)
                except Exception:
                    book = None
                if book:
                    steps_text = describe_steps(book.get("steps") or [])
            return {
                "title": f"Run saved playbook: {name}"[:120],
                "recipient": "",
                "destination": "recorded mouse clicks and keys",
                "content": steps_text or f'Playbook "{name}"',
                "consequences": "Auren will replay these recorded clicks and keys on your desktop. This can change data in the target app.",
            }
        if action.type == ActionType.RUN_COMMAND:
            command = str(p.get("command") or action.target or "").strip()
            cwd = str(p.get("cwd") or p.get("path") or "").strip() or str(Path.home())
            return {
                "title": f"Run command: {command}"[:120],
                "recipient": "",
                "destination": cwd,
                "content": f"Command:\n{command}\n\nFolder: {cwd}",
                "consequences": "Auren will run this exact command on your computer. It can change files or settings in this folder.",
            }
        if action.type == ActionType.WRITE_CODE_FILE:
            destination = str(p.get("path") or action.target or "")
            try:
                preview = code_workspace.preview_write(destination, p.get("content", ""))
                diff = preview["diff"]
                created = preview["created"]
                resolved = preview["path"]
            except Exception as exc:
                diff, created, resolved = f"(diff preview failed: {exc})", False, destination
            name = Path(resolved).name or resolved
            return {
                "title": (f"Create code file: {name}" if created else f"Edit code file: {name}")[:120],
                "recipient": "",
                "destination": resolved,
                "content": diff,
                "consequences": "Auren will write this file. Check the diff (lines with - are removed, lines with + are added).",
            }
        if action.type == ActionType.WHATSAPP_SEND:
            recipient = str(p.get("contact", "")).strip()
            content = str(p.get("message", ""))
            return {
                "title": f"Send WhatsApp message to {recipient}",
                "recipient": recipient,
                "destination": "WhatsApp",
                "content": content,
                "consequences": "The message will be delivered to this contact immediately. This cannot be undone.",
            }
        if action.type == ActionType.EMAIL_SEND:
            recipient = str(p.get("to", "")).strip()
            content = f"Subject: {p.get('subject', '')}\n\n{p.get('body', '')}"
            return {
                "title": f"Send email to {recipient}",
                "recipient": recipient,
                "destination": "Gmail",
                "content": content,
                "consequences": "The email will be sent from your Gmail account immediately. This cannot be undone.",
            }
        if action.type == ActionType.DELETE_FILE:
            destination = str(p.get("path") or action.target or "")
            if bool(p.get("recursive", False)):
                try:
                    resolved = documents.resolve_path(destination)
                except Exception:
                    resolved = None
                if resolved is not None and resolved.is_dir():
                    try:
                        count = sum(1 for _ in resolved.rglob("*"))
                    except OSError:
                        count = 0
                    return {
                        "title": f"Delete folder and all contents: {resolved.name}",
                        "recipient": "",
                        "destination": str(resolved),
                        "content": f"Delete this folder and everything inside it ({count} items): {resolved}",
                        "consequences": "The folder and all files inside it will be removed from disk. This cannot be undone.",
                    }
            return {
                "title": f"Delete file: {Path(destination).name or destination}",
                "recipient": "",
                "destination": destination,
                "content": f"Delete the file: {destination}",
                "consequences": "The file will be removed from disk. This cannot be undone.",
            }
        return {
            "title": f"Approve: {action.describe()}"[:120],
            "recipient": "",
            "destination": action.target,
            "content": json.dumps(action.params, ensure_ascii=False, default=str)[:1500],
            "consequences": decision.reason or "This action changes existing data.",
        }

    def _request_approval(self, ctx: TaskContext, action: Action, decision: PolicyDecision) -> tuple[str, ApprovalRequest]:
        details = self._approval_details(action, decision)
        request = self.policy.approvals.create(
            task_id=ctx.task_id,
            action=action,
            risk=decision.risk,
            title=details["title"],
            recipient=details["recipient"],
            destination=details["destination"],
            content=details["content"],
            consequences=details["consequences"],
        )
        ctx.approvals.append(request)
        self.state.record_approval(request)
        self._set_status(ctx, TaskStatus.WAITING_APPROVAL)
        self._emit("approval_required", task_id=ctx.task_id, request=request.model_dump())

        outcome = "pending"
        if self._approval_handler is not None:
            try:
                approved = bool(self._approval_handler(request))
            except Exception:
                approved = False
            if approved and self.policy.approvals.approve(request.id, request.signature):
                outcome = "approved"
            elif approved:
                outcome = "expired"
            else:
                self.policy.approvals.deny(request.id)
                outcome = "denied"
        else:
            gate: dict[str, Any] = {"event": threading.Event(), "approved": False, "cancelled": False}
            with self._lock:
                self._pending_approvals[request.id] = gate
            timeout = max(0.5, request.expires_at - time.time())
            signaled = self._wait_for(gate["event"], timeout=timeout)
            with self._lock:
                self._pending_approvals.pop(request.id, None)
            if self._interrupted() or gate.get("cancelled"):
                outcome = "stopped"
            elif not signaled:
                self.policy.approvals.expire_stale()
                outcome = "expired"
            elif gate.get("approved"):
                current = self.policy.approvals.get(request.id)
                if current is not None and current.status == ApprovalStatus.APPROVED:
                    outcome = "approved"
                else:
                    outcome = current.status.value if current is not None else "invalidated"
            else:
                outcome = "denied"

        status_map = {
            "approved": ApprovalStatus.APPROVED,
            "denied": ApprovalStatus.DENIED,
            "expired": ApprovalStatus.EXPIRED,
        }
        if outcome in status_map:
            self.state.update_approval(request.id, status_map[outcome])
        elif outcome == "stopped":
            self.policy.approvals.invalidate_all()
            self.state.update_approval(request.id, ApprovalStatus.INVALIDATED)
        self._emit("approval_resolved", task_id=ctx.task_id, approval_id=request.id, outcome=outcome, request=request.model_dump())
        if outcome == "approved":
            # The click on Approve is real user input. Do not treat it as a
            # takeover or pause the task right after the approval.
            if self.activity is not None:
                try:
                    self.activity.reset()
                except Exception:
                    pass
            self._set_status(ctx, TaskStatus.RUNNING)
        return outcome, request

    # ---- recording --------------------------------------------------------
    def _record(
        self,
        ctx: TaskContext,
        action: Action,
        result: ActionResult,
        *,
        verified: bool,
        risk: RiskLevel,
        note: str = "",
    ) -> StepEntry:
        entry = ctx.record(action, result, verified=verified, risk=risk, note=note)
        self.state.record_step(
            ctx.task_id,
            step_no=entry.step_no,
            action=action,
            result=result,
            verified=verified,
            risk=entry.risk,
        )
        self._emit(
            "action_result",
            task_id=ctx.task_id,
            step_no=entry.step_no,
            action=action.model_dump(),
            description=action.describe(),
            success=entry.success,
            verified=entry.verified,
            risk=entry.risk,
            summary=entry.summary,
            observation=result.observation[:2000],
        )
        return entry

    def _record_failure(self, ctx: TaskContext, action: Action, error: str, risk: str = "green") -> StepEntry:
        result = ActionResult(success=False, error=error)
        entry = ctx.record(action, result, verified=False, risk=RiskLevel(risk) if risk in RiskLevel._value2member_map_ else RiskLevel.GREEN, note="failed")
        self.state.record_step(
            ctx.task_id, step_no=entry.step_no, action=action, result=result, verified=False, risk=entry.risk
        )
        self._emit(
            "action_result",
            task_id=ctx.task_id,
            step_no=entry.step_no,
            action=action.model_dump(),
            description=action.describe(),
            success=False,
            verified=False,
            risk=entry.risk,
            summary=entry.summary,
            observation="",
        )
        return entry

    def _context_summary(self) -> str:
        active = wm.get_active_window()
        titles = "; ".join(f"'{w.title[:40]}'" for w in wm.enumerate_windows()[:10])
        return f"Active window: {active.title if active else 'unknown'}\nOpen windows: {titles or 'none'}"

    def _apply_recovery(
        self, ctx: TaskContext, action: Action, error: str
    ) -> tuple[RecoveryAction, str]:
        decision = self.recovery.decide(action, error, ctx.signature_counts, ctx.consecutive_failures)
        self._emit(
            "recovery",
            task_id=ctx.task_id,
            decision=decision.action.value,
            reason=decision.reason,
            hint=decision.hint,
        )
        if decision.action == RecoveryAction.REPLAN and self._planner is not None and ctx.plan is not None and ctx.replans < 2:
            try:
                ctx.plan = self._planner.replan(
                    ctx.goal,
                    ctx.plan,
                    ctx.history_text(),
                    f"Last action failed: {action.describe()}\nError: {error}",
                )
                ctx.replans += 1
                self.state.set_plan(ctx.task_id, ctx.goal, len(ctx.plan.steps))
                self._emit("plan", task_id=ctx.task_id, plan=ctx.plan.model_dump())
            except Exception as exc:
                log.warning("Replanning failed: %s", exc)
        return decision.action, decision.hint

    # ---- pacing, takeover and loop guard ----------------------------------
    _SPEED_PAUSES = {"fast": 0.0, "balanced": 0.2, "careful": 0.7}

    def _plan_only(self) -> bool:
        if self.settings is None:
            return False
        try:
            return bool(self.settings.get_bool("plan_only", False))
        except Exception:
            return False

    def _speed_key(self) -> str:
        mode = ""
        if self.settings is not None:
            try:
                mode = str(self.settings.get("speed_mode", "") or "").strip().lower()
            except Exception:
                mode = ""
        if mode not in self._SPEED_PAUSES:
            mode = str(getattr(self.config, "speed_mode", "balanced") or "balanced").strip().lower()
        return mode if mode in self._SPEED_PAUSES else "balanced"

    def _pace(self, action: Action) -> None:
        """Small settle pause after UI actions, based on the speed mode."""
        if action.type not in VISUAL_ACTIONS:
            return
        pause = self._SPEED_PAUSES[self._speed_key()]
        if pause <= 0:
            return
        deadline = time.monotonic() + pause
        while time.monotonic() < deadline:
            if self._interrupted():
                return
            time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))

    def _takeover_enabled(self) -> bool:
        if self.activity is None:
            return False
        if not bool(getattr(self.config, "auto_pause_on_user", True)):
            return False
        if self.settings is not None:
            try:
                if not bool(self.settings.get("takeover_pause", True)):
                    return False
            except Exception:
                pass
        return True

    def _yield_to_user(self, ctx: TaskContext) -> bool:
        """Pause while the real user moves the mouse or types. False = stopped."""
        if not ctx.involves_ui or not self._takeover_enabled():
            return not self._interrupted()
        try:
            active = bool(self.activity.is_user_active())
        except Exception:
            return not self._interrupted()
        if not active:
            return not self._interrupted()
        self._emit("takeover", task_id=ctx.task_id, active=True)
        self._emit("status", task_id=ctx.task_id, status=TaskStatus.RUNNING.value, message="Paused while you use the mouse or keyboard...")
        ok = True
        try:
            ok = bool(self.activity.wait_until_idle(self._interrupted, idle_for=1.2))
        except Exception:
            log.debug("Takeover wait failed", exc_info=True)
        self._emit("takeover", task_id=ctx.task_id, active=False)
        return ok and not self._interrupted()

    # ---- main loop --------------------------------------------------------
    def _run(self, ctx: TaskContext, text: str) -> dict[str, Any]:
        # 0. Pre-checks: emergency stop and permanent payment blocker.
        if self.emergency_stop.is_stopped():
            return self._finish(ctx, TaskStatus.STOPPED, "Emergency stop is active. Clear it before starting a task.")
        blocked = self.policy.payment_blocker.check_intent(text)
        if blocked.blocked:
            self._emit("blocked", task_id=ctx.task_id, reason=blocked.reason, message=blocked.message, categories=list(blocked.categories))
            return self._finish(ctx, TaskStatus.BLOCKED, blocked.message, result=blocked.reason)

        # Fixed local commands run with no AI call, through the same safety gate.
        quick = match_quick_command(text)
        if quick is not None:
            ctx.goal = text
            self.state.set_goal(ctx.task_id, ctx.goal)
            decision = self.policy.evaluate(quick, task_id=ctx.task_id, goal_text=text)
            if decision.blocked:
                self._emit("blocked", task_id=ctx.task_id, reason=decision.reason, message=decision.reason)
                return self._finish(ctx, TaskStatus.BLOCKED, decision.reason, result=decision.reason)
            if not decision.requires_approval:
                self._emit("assistant_message", task_id=ctx.task_id, text="Running a built-in quick command (no AI).", role="status")
                self._emit("action_selected", task_id=ctx.task_id, action=quick.model_dump(), description=quick.describe(), reason=quick.reason)
                self._emit("action_started", task_id=ctx.task_id, action=quick.model_dump(), description=quick.describe(), risk=decision.risk.value)
                result = self.engine.execute(quick)
                verify = self.verifier.verify(quick, result)
                self._record(ctx, quick, result, verified=verify.verified, risk=decision.risk)
                if result.success:
                    return self._finish(ctx, TaskStatus.COMPLETED, result.message or result.summary() or "Done.")
                return self._finish(ctx, TaskStatus.FAILED, result.error or result.message or "The quick command failed.")

        self._set_status(ctx, TaskStatus.RUNNING, "Understanding your request...")
        self._emit("assistant_message", task_id=ctx.task_id, text="Understanding your request...", role="status")

        try:
            self._ensure_brain()
        except Exception as exc:
            return self._finish(ctx, TaskStatus.FAILED, f"AI is not configured correctly: {exc}")

        # 1. Interpret.
        t_phase = time.monotonic()
        try:
            intent = self._interpreter.interpret(text)
        except (GeminiError, ResponseValidationError) as exc:
            return self._finish(ctx, TaskStatus.FAILED, f"I could not understand the request: {exc}")
        except Exception as exc:
            log.exception("Interpreter error")
            return self._finish(ctx, TaskStatus.FAILED, f"I could not understand the request: {exc}")

        log.info("Timing task=%s phase=interpret %.2fs", ctx.task_id, time.monotonic() - t_phase)
        # The interpreted goal gets its own payment scan (model may rephrase).
        goal_block = self.policy.payment_blocker.check_intent(intent.goal)
        if goal_block.blocked:
            self._emit("blocked", task_id=ctx.task_id, reason=goal_block.reason, message=goal_block.message, categories=list(goal_block.categories))
            return self._finish(ctx, TaskStatus.BLOCKED, goal_block.message, result=goal_block.reason)

        ctx.goal = intent.goal
        ctx.category = intent.category or "general"
        ctx.involves_ui = bool(intent.involves_ui)
        firefox_requested = self._asks_for_firefox(f"{text} {ctx.goal}")
        memory_text = ""
        if self.memory is not None:
            try:
                memory_text = self.memory.notes_for(f"{text} {ctx.goal}")
            except Exception:
                log.debug("Reading the task notes failed", exc_info=True)
        self.state.set_goal(ctx.task_id, ctx.goal)
        self._emit("intent", task_id=ctx.task_id, intent=intent.model_dump())
        self._emit("assistant_message", task_id=ctx.task_id, text=intent.summary or intent.goal, role="status")

        if intent.needs_clarification and intent.clarification_question.strip():
            answer = self._ask_user(ctx, intent.clarification_question)
            if answer is None:
                return self._finish(ctx, TaskStatus.STOPPED, "Task stopped while waiting for your answer.")
            ctx.clarifications.append(Clarification(question=intent.clarification_question, answer=answer))

        # 2. Plan.
        self._set_status(ctx, TaskStatus.RUNNING, "Making a plan...")
        t_phase = time.monotonic()
        try:
            plan = self._planner.create_plan(intent, context_text=self._context_summary(), notes_text=memory_text)
        except (GeminiError, ResponseValidationError) as exc:
            return self._finish(ctx, TaskStatus.FAILED, f"I could not create a plan: {exc}")
        if plan.needs_clarification and plan.clarification_question.strip() and not ctx.clarifications:
            answer = self._ask_user(ctx, plan.clarification_question)
            if answer is None:
                return self._finish(ctx, TaskStatus.STOPPED, "Task stopped while waiting for your answer.")
            ctx.clarifications.append(Clarification(question=plan.clarification_question, answer=answer))
        log.info("Timing task=%s phase=plan %.2fs", ctx.task_id, time.monotonic() - t_phase)
        ctx.plan = plan
        self.state.set_plan(ctx.task_id, ctx.goal, len(plan.steps))
        self._emit("plan", task_id=ctx.task_id, plan=plan.model_dump())

        if self._plan_only():
            lines = "\n".join(f"{step.id}. {step.description}" for step in plan.steps) or "(no steps)"
            return self._finish(ctx, TaskStatus.COMPLETED, f"Plan only. Nothing was run.\n{lines}")

        # 3. Dynamic execution loop.
        note = ""
        browser_mismatches = 0
        guard = ProgressGuard()
        while ctx.steps_used < ctx.max_steps:
            if not self._yield_to_user(ctx):
                return self._finish(ctx, TaskStatus.STOPPED, "Task stopped before completion.")
            if not self._wait_if_paused(ctx):
                return self._finish(ctx, TaskStatus.STOPPED, "Task stopped before completion.")
            if self.emergency_stop.is_stopped():
                return self._finish(ctx, TaskStatus.STOPPED, "Emergency stop was pressed. Automation halted.")
            if self._stop_event.is_set():
                return self._finish(ctx, TaskStatus.STOPPED, "Task stopped by the user before completion.")

            got_visual_last = (
                ctx.last_action is not None
                and ctx.last_action.type in VISUAL_ACTIONS
                and (ctx.last_action_ok is True or ctx.last_action_ok is None)
            ) or (ctx.last_action_ok is False and ctx.involves_ui)
            self._set_status(ctx, TaskStatus.RUNNING, "Thinking about the next step...")
            t_step = time.monotonic()
            observation, screenshot = self._observe(ctx, want_visual=got_visual_last)
            t_observe = time.monotonic() - t_step

            # Local loop guard: stop or steer the model when nothing changes.
            stall = guard.observe(observation, screenshot, track=ctx.involves_ui)
            if stall.level != "ok":
                self._emit("progress", task_id=ctx.task_id, level=stall.level, reason=stall.reason, hint=stall.hint)
                if stall.level == "stop":
                    return self._finish(
                        ctx,
                        TaskStatus.FAILED,
                        f"I stopped early to avoid a loop. {stall.reason} {stall.hint}".strip(),
                        result=stall.reason,
                    )
                observation += f"\n\nProgress check (local): {stall.reason} {stall.hint}"
                note = stall.hint or note

            t_model = time.monotonic()
            try:
                action = self._planner.next_action(
                    goal=ctx.goal,
                    plan=ctx.plan,
                    history_text=ctx.history_text(),
                    observation=observation,
                    user_answers_text=ctx.answers_text(),
                    screenshot=screenshot,
                    note=note,
                    memory_text=memory_text,
                )
            except ResponseValidationError as exc:
                ctx.consecutive_failures += 1
                if ctx.consecutive_failures >= self.recovery.max_consecutive_failures:
                    return self._finish(ctx, TaskStatus.FAILED, f"Gemini kept returning an unusable action: {exc}")
                note = f"Your previous reply was not a valid action ({exc}). Reply with one valid action JSON."
                self._emit("warning", task_id=ctx.task_id, message=note)
                continue
            except GeminiError as exc:
                return self._finish(ctx, TaskStatus.FAILED, f"Gemini error: {exc}")
            except Exception as exc:
                log.exception("Planner error")
                return self._finish(ctx, TaskStatus.FAILED, f"I could not choose the next action: {exc}")

            t_model = time.monotonic() - t_model
            note = ""
            ctx.last_action = action
            ctx.last_action_ok = None
            self._emit(
                "action_selected",
                task_id=ctx.task_id,
                action=action.model_dump(),
                description=action.describe(),
                reason=action.reason,
            )

            # 3a. FINISH.
            if action.type == ActionType.FINISH:
                summary_param = str(action.params.get("summary", "")).strip()
                check = None
                if ctx.history:
                    try:
                        check = self._planner.check_completion(
                            goal=ctx.goal, plan=ctx.plan, history_text=ctx.history_text()
                        )
                    except Exception as exc:
                        log.warning("Completion check failed: %s", exc)
                ctx.finish_attempts += 1
                remaining = ctx.max_steps - ctx.steps_used
                if check is not None and not check.complete and ctx.finish_attempts < 2 and remaining >= 2:
                    missing = "; ".join(check.missing[:5]) or check.summary or "unclear"
                    note = (
                        f"The verifier says the goal is not complete yet. Missing: {missing}. "
                        "Take the next concrete action to finish the task. Do not finish yet."
                    )
                    self._emit(
                        "verification",
                        task_id=ctx.task_id,
                        complete=False,
                        missing=check.missing,
                        summary=check.summary,
                    )
                    continue
                final_summary = ""
                if ctx.history:
                    try:
                        final_summary = self._planner.summarize(
                            goal=ctx.goal,
                            status="completed",
                            history_text=ctx.history_text(),
                            extra=(check.summary if check is not None and check.summary else summary_param),
                        )
                    except Exception as exc:
                        log.warning("Summary failed: %s", exc)
                if check is not None and not check.complete:
                    parts = ["Auren could not confirm that the task is complete."]
                    if check.summary:
                        parts.append(check.summary)
                    if check.missing:
                        parts.append("Missing: " + "; ".join(check.missing))
                    if summary_param:
                        parts.append(summary_param)
                    return self._finish(ctx, TaskStatus.FAILED, " ".join(parts).strip())
                final_summary = final_summary or (check.summary if check is not None else "") or summary_param or "Task completed."
                if check is not None and check.complete and check.summary and final_summary == check.summary:
                    pass
                return self._finish(ctx, TaskStatus.COMPLETED, final_summary, result=summary_param)

            # 3b. ASK_USER.
            if action.type == ActionType.ASK_USER:
                question = str(action.params.get("question") or action.target or "").strip()
                if not question:
                    self._record_failure(ctx, action, "ask_user needs a question in params.question.")
                    note = "ask_user needs params.question."
                    if ctx.consecutive_failures >= self.recovery.max_consecutive_failures:
                        return self._finish(ctx, TaskStatus.FAILED, "Auren could not form a valid question for you.")
                    continue
                if ctx.ask_user_count >= 6:
                    return self._finish(ctx, TaskStatus.FAILED, "I needed too many answers to continue safely. Please restate the task with more detail.")
                answer = self._ask_user(ctx, question)
                if answer is None:
                    return self._finish(ctx, TaskStatus.STOPPED, "Task stopped while waiting for your answer.")
                ctx.clarifications.append(Clarification(question=question, answer=answer))
                entry = ctx.record_user_answer(action, question, answer)
                self.state.record_step(
                    ctx.task_id,
                    step_no=entry.step_no,
                    action=action,
                    result=ActionResult(success=True, message=entry.summary),
                    verified=True,
                    risk="green",
                )
                self._emit(
                    "action_result",
                    task_id=ctx.task_id,
                    step_no=entry.step_no,
                    action=action.model_dump(),
                    description=action.describe(),
                    success=True,
                    verified=True,
                    risk="green",
                    summary=entry.summary,
                    observation="",
                )
                note = f"The user answered your question: {answer}"
                continue

            # 3c. Loop guard: budget for repeated screenshot actions.
            blocked_by_guard = guard.before_action(action)
            if blocked_by_guard.level == "block":
                ctx.consecutive_failures += 1
                self._record_failure(ctx, action, blocked_by_guard.reason)
                self._emit("progress", task_id=ctx.task_id, level="nudge", reason=blocked_by_guard.reason, hint=blocked_by_guard.hint)
                if ctx.consecutive_failures >= self.recovery.max_consecutive_failures:
                    return self._finish(
                        ctx,
                        TaskStatus.FAILED,
                        f"I stopped early to avoid a loop. {blocked_by_guard.reason}",
                        result=blocked_by_guard.reason,
                    )
                note = blocked_by_guard.hint
                continue

            # 3d. Safety gate, after the named-browser check (independent of the model).
            mismatch = self._browser_mismatch(action, firefox_requested)
            if mismatch:
                browser_mismatches += 1
                ctx.consecutive_failures += 1
                self._record_failure(ctx, action, mismatch)
                self._emit("warning", task_id=ctx.task_id, message=mismatch)
                if browser_mismatches >= 3:
                    return self._finish(
                        ctx,
                        TaskStatus.FAILED,
                        "You asked for Firefox, but the AI kept choosing the Chrome browser actions, so I stopped. "
                        "Nothing was opened by those actions.",
                        result=mismatch,
                    )
                note = mismatch
                continue
            decision = self.policy.evaluate(action, task_id=ctx.task_id, goal_text="")
            if decision.blocked:
                if self.emergency_stop.is_stopped():
                    return self._finish(ctx, TaskStatus.STOPPED, "Emergency stop is active. The action was not executed.")
                # Permanent payment block: never offers approval, stores no payment details.
                self.policy.payment_blocker.check_action(action)  # refresh decision for record
                safe_meta = self._safe_blocked_record(action, decision)
                self._record_failure(ctx, action, decision.reason, risk="blocked")
                self._emit("blocked", task_id=ctx.task_id, reason=decision.reason, message=self.policy.payment_blocker_message(), meta=safe_meta)
                return self._finish(ctx, TaskStatus.BLOCKED, self.policy.payment_blocker_message(), result=decision.reason)

            approval_id: str | None = None
            if decision.requires_approval:
                outcome, req = self._request_approval(ctx, action, decision)
                if outcome == "stopped":
                    return self._finish(ctx, TaskStatus.STOPPED, "Task stopped while waiting for approval. The action was not executed.")
                if outcome == "expired":
                    self._record_failure(ctx, action, "Approval request expired before a decision. The action was not executed.", risk=decision.risk.value)
                    return self._finish(ctx, TaskStatus.STOPPED, "The approval request expired, so Auren stopped. Nothing was sent or changed.")
                if outcome != "approved":
                    self._record_failure(ctx, action, f"User denied the action ({outcome}). Nothing was executed.", risk=decision.risk.value)
                    return self._finish(ctx, TaskStatus.STOPPED, "You denied the action, so Auren stopped. Nothing was sent or changed.")
                approval_id = req.id
                ok, why = self.policy.can_run(action, approval_id=approval_id, task_id=ctx.task_id)
                if not ok:
                    self._record_failure(ctx, action, f"The approved action could not run: {why}", risk=decision.risk.value)
                    return self._finish(ctx, TaskStatus.STOPPED, f"The approval was not valid for this action: {why} Nothing was executed.")
            else:
                if self.emergency_stop.is_stopped() or self._stop_event.is_set():
                    return self._finish(ctx, TaskStatus.STOPPED, "Task stopped before the action was executed.")
                # Re-check the payment blocker at the last moment (defence in depth).
                late = self.policy.payment_blocker.check_action(action)
                if late.blocked:
                    self._record_failure(ctx, action, late.reason, risk="blocked")
                    self._emit("blocked", task_id=ctx.task_id, reason=late.reason, message=late.message, meta=self._safe_blocked_record(action, decision))
                    return self._finish(ctx, TaskStatus.BLOCKED, late.message, result=late.reason)

            # 3d. Execute.
            self._set_status(ctx, TaskStatus.RUNNING, "Working: " + action.describe()[:120])
            if action.type == ActionType.FOLDER_SIZES:
                self._emit(
                    "assistant_message",
                    task_id=ctx.task_id,
                    text="Measuring folder sizes. Large folders can take up to a minute or two. You can stop the task at any time.",
                    role="status",
                )
            self._emit("action_started", task_id=ctx.task_id, action=action.model_dump(), description=action.describe(), risk=decision.risk.value)
            t_action = time.monotonic()
            result = self.engine.execute(action)
            log.info(
                "Timing task=%s step=%s action=%s observe=%.2fs model=%.2fs action_time=%.2fs total=%.2fs",
                ctx.task_id, ctx.steps_used + 1, action.type.value, t_observe, t_model,
                time.monotonic() - t_action, time.monotonic() - t_step,
            )
            verify = self.verifier.verify(action, result)
            self._record(ctx, action, result, verified=verify.verified, risk=decision.risk, note=("approved" if approval_id else ""))

            if not result.success:
                error = result.error or result.message or "Action failed."
                if self.emergency_stop.is_stopped() or "emergency stop" in error.lower():
                    return self._finish(ctx, TaskStatus.STOPPED, "Emergency stop was pressed. Automation halted.")
                if self._stop_event.is_set():
                    return self._finish(ctx, TaskStatus.STOPPED, "Task stopped by the user.")
                recovery_action, hint = self._apply_recovery(ctx, action, error)
                if recovery_action == RecoveryAction.ABORT:
                    return self._finish(
                        ctx,
                        TaskStatus.FAILED,
                        f"I stopped after repeated failures. Last problem: {error}",
                        result=error,
                    )
                if recovery_action == RecoveryAction.ASK_USER:
                    if ctx.ask_user_count >= 6:
                        return self._finish(ctx, TaskStatus.FAILED, f"I could not continue safely: {error}")
                    question = (
                        f"{hint} Problem: {error} How would you like me to proceed?"
                        if hint
                        else f"I hit a problem: {error} How would you like me to proceed?"
                    )
                    answer = self._ask_user(ctx, question)
                    if answer is None:
                        return self._finish(ctx, TaskStatus.STOPPED, "Task stopped while waiting for your answer.")
                    ctx.clarifications.append(Clarification(question=question, answer=answer))
                    entry = ctx.record_user_answer(action, question, answer)
                    self.state.record_step(
                        ctx.task_id,
                        step_no=entry.step_no,
                        action=action,
                        result=ActionResult(success=True, message=entry.summary),
                        verified=True,
                        risk="green",
                    )
                    self._emit(
                        "action_result",
                        task_id=ctx.task_id,
                        step_no=entry.step_no,
                        action=action.model_dump(),
                        description=action.describe(),
                        success=True,
                        verified=True,
                        risk="green",
                        summary=entry.summary,
                        observation="",
                    )
                    note = f"The user answered your question: {answer}"
                    continue
                note = hint or "The action failed. Check the observation and try a different approach."
                continue
            if not verify.verified:
                note = (
                    f"The action ran but could not be verified automatically ({verify.note}). "
                    "Do not claim success for it. Verify it with another action or report it as unconfirmed."
                )
            elif verify.note and verify.note not in ("Reported successful by the executor.",):
                note = "Verification: " + verify.note
            # 3e. Loop guard: repeated identical actions stop the task early.
            loop_verdict = guard.after_action(action, result.success, ctx.signature_counts)
            if loop_verdict.level != "ok":
                self._emit("progress", task_id=ctx.task_id, level=loop_verdict.level, reason=loop_verdict.reason, hint=loop_verdict.hint)
                if loop_verdict.level == "stop":
                    return self._finish(
                        ctx,
                        TaskStatus.FAILED,
                        f"I stopped early to avoid a loop. {loop_verdict.reason} {loop_verdict.hint}".strip(),
                        result=loop_verdict.reason,
                    )
                note = (note + " " + loop_verdict.hint).strip()
            self._pace(action)

        return self._finish(
            ctx,
            TaskStatus.FAILED,
            f"I reached the step limit ({ctx.max_steps} actions) before completing the task. {ctx.last_error}".strip(),
            result=ctx.last_error,
        )

    @staticmethod
    def _safe_blocked_record(action: Action, decision: PolicyDecision) -> dict[str, str]:
        """Metadata for a blocked attempt. Deliberately excludes content/params."""
        return {
            "action_type": action.type.value,
            "risk": decision.risk.value,
            "reason": decision.reason[:300],
        }
