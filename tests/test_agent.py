"""Agent loop tests: orchestration, approvals, recovery, pause, consent."""
from __future__ import annotations

import threading
import time
from pathlib import Path

from computer.window_manager import WindowInfo
from models.actions import ActionResult
from models.approvals import RiskLevel
from models.tasks import InterpretedIntent, TaskPlan
from safety.approval_manager import ApprovalManager
from safety.emergency_stop import EMERGENCY_STOP
from safety.policy_engine import PolicyEngine
from tests.conftest import (
    FakeInterpreter,
    FakePlanner,
    FakeWhatsApp,
    RecordingEngine,
    action,
    collect_events,
    event_kinds,
    make_orchestrator,
)
from agent.execution_engine import ExecutionEngine


class CapturingPlanner(FakePlanner):
    """FakePlanner that also stores the user answers it was given."""

    def __init__(self, actions=None, *, complete=True):
        super().__init__(actions, complete=complete)
        self.answers: list[str] = []

    def next_action(self, **kwargs):
        self.answers.append(kwargs.get("user_answers_text", ""))
        return super().next_action(**kwargs)


def _wait_until(predicate, timeout=5.0, interval=0.02) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


# ---------------------------------------------------------------------------
# Happy path with the real execution engine
# ---------------------------------------------------------------------------
def test_multi_step_file_task_completes(env, tmp_path):
    source = tmp_path / "report.txt"
    source.write_text("Quarterly report\nSales: 10\n", encoding="utf-8")
    out_xlsx = tmp_path / "out" / "summary.xlsx"

    planner = FakePlanner(
        [
            action("find_files", query="report", directory=str(tmp_path), extensions=["txt"]),
            action("read_document", path=str(source)),
            action(
                "create_spreadsheet",
                path=str(out_xlsx),
                sheets=[{"name": "Summary", "rows": [["Item", "Value"], ["Sales", 10]]}],
            ),
            action("finish", summary="Created the summary spreadsheet."),
        ]
    )
    interpreter = FakeInterpreter(goal="Summarize report.txt into an Excel sheet", category="files")
    engine = ExecutionEngine()
    orch = make_orchestrator(env, planner=planner, interpreter=interpreter, engine=engine)
    events = collect_events(orch)

    result = orch.run_task("Summarize report.txt into summary.xlsx")

    assert result["status"] == "completed"
    assert out_xlsx.is_file()

    import openpyxl

    wb = openpyxl.load_workbook(str(out_xlsx))
    try:
        ws = wb["Summary"]
        assert ws["A1"].value == "Item"
        assert ws["A2"].value == "Sales"
        assert ws["B2"].value == 10
    finally:
        wb.close()

    task = env.history.get_task(result["task_id"])
    assert task["status"] == "completed"
    assert len(task["steps"]) == 3
    assert [s["action_type"] for s in task["steps"]] == [
        "find_files",
        "read_document",
        "create_spreadsheet",
    ]
    assert all(s["success"] == 1 and s["verified"] == 1 for s in task["steps"])
    assert "action_result" in event_kinds(events)


# ---------------------------------------------------------------------------
# WhatsApp: approval, denial, expiry
# ---------------------------------------------------------------------------
def test_whatsapp_send_runs_only_after_approval(env):
    whatsapp = FakeWhatsApp()
    planner = FakePlanner(
        [
            action("whatsapp_send", contact="Mom", message="Dinner at 8"),
            action("finish", summary="Message sent."),
        ]
    )
    interpreter = FakeInterpreter(goal="Message Mom on WhatsApp about dinner", category="communication")
    engine = ExecutionEngine(whatsapp=whatsapp)
    orch = make_orchestrator(
        env,
        planner=planner,
        interpreter=interpreter,
        engine=engine,
        approval_handler=lambda request: True,
    )
    events = collect_events(orch)

    result = orch.run_task('Send "Dinner at 8" to Mom on WhatsApp')

    assert result["status"] == "completed"
    assert whatsapp.sent == [("Mom", "Dinner at 8")]

    kinds = event_kinds(events)
    assert "approval_required" in kinds
    resolved = [e for e in events if e["kind"] == "approval_resolved"]
    assert len(resolved) == 1
    assert resolved[0]["outcome"] == "approved"

    task = env.history.get_task(result["task_id"])
    assert task["status"] == "completed"
    assert len(task["approvals"]) == 1
    approval = task["approvals"][0]
    assert approval["status"] == "approved"
    assert approval["recipient"] == "Mom"
    assert "Dinner at 8" in approval["content"]


def test_whatsapp_send_denied_does_not_send(env):
    whatsapp = FakeWhatsApp()
    planner = FakePlanner(
        [
            action("whatsapp_send", contact="Mom", message="Dinner at 8"),
            action("finish", summary="Message sent."),
        ]
    )
    interpreter = FakeInterpreter(goal="Message Mom on WhatsApp", category="communication")
    engine = ExecutionEngine(whatsapp=whatsapp)
    orch = make_orchestrator(
        env,
        planner=planner,
        interpreter=interpreter,
        engine=engine,
        approval_handler=lambda request: False,
    )
    events = collect_events(orch)

    result = orch.run_task('Send "Dinner at 8" to Mom on WhatsApp')

    assert result["status"] == "stopped"
    assert whatsapp.sent == []
    resolved = [e for e in events if e["kind"] == "approval_resolved"]
    assert resolved and resolved[0]["outcome"] == "denied"

    task = env.history.get_task(result["task_id"])
    assert task["status"] == "stopped"
    assert task["approvals"][0]["status"] == "denied"


def test_unanswered_approval_expires_and_nothing_is_sent(env):
    whatsapp = FakeWhatsApp()
    policy = PolicyEngine(
        approval_manager=ApprovalManager(ttl_seconds=1),
        emergency_stop=EMERGENCY_STOP,
        settings=env.settings,
    )
    planner = FakePlanner(
        [
            action("whatsapp_send", contact="Mom", message="Dinner at 8"),
            action("finish", summary="Message sent."),
        ]
    )
    interpreter = FakeInterpreter(goal="Message Mom on WhatsApp", category="communication")
    engine = ExecutionEngine(whatsapp=whatsapp)
    orch = make_orchestrator(env, planner=planner, interpreter=interpreter, engine=engine, policy=policy)
    events: list[dict] = []
    done = threading.Event()

    def sink(event):
        events.append(event)
        if event.get("kind") == "finished":
            done.set()

    orch.subscribe(sink)
    orch.start_task('Send "Dinner at 8" to Mom on WhatsApp')
    assert done.wait(10.0), "task did not finish after the approval expired"

    finished = [e for e in events if e["kind"] == "finished"][-1]
    assert finished["status"] == "stopped"
    assert "expired" in finished["summary"].lower()
    assert whatsapp.sent == []
    resolved = [e for e in events if e["kind"] == "approval_resolved"]
    assert resolved and resolved[0]["outcome"] == "expired"
    task = env.history.get_task(finished["task_id"])
    assert task["status"] == "stopped"
    assert task["approvals"][0]["status"] == "expired"


# ---------------------------------------------------------------------------
# Payment blocker inside the agent loop
# ---------------------------------------------------------------------------
def test_payment_task_never_reaches_model_or_engine(env):
    interpreter = FakeInterpreter(goal="Pay the bill")
    engine = RecordingEngine()
    orch = make_orchestrator(env, interpreter=interpreter, engine=engine)
    events = collect_events(orch)

    result = orch.run_task("Pay my electricity bill")

    assert result["status"] == "blocked"
    assert interpreter.calls == []
    assert engine.calls == []
    kinds = event_kinds(events)
    assert "blocked" in kinds
    assert "approval_required" not in kinds


def test_rephrased_payment_goal_is_blocked_after_interpretation(env):
    interpreter = FakeInterpreter(goal="Pay my electricity bill via UPI")
    planner = FakePlanner([action("finish")])
    engine = RecordingEngine()
    orch = make_orchestrator(env, interpreter=interpreter, planner=planner, engine=engine)
    events = collect_events(orch)

    result = orch.run_task("Open the electricity portal and settle the amount due")

    assert interpreter.calls == ["Open the electricity portal and settle the amount due"]
    assert result["status"] == "blocked"
    assert engine.calls == []
    assert planner.next_action_calls == 0
    kinds = event_kinds(events)
    assert "blocked" in kinds
    assert "approval_required" not in kinds


def test_payment_action_from_model_is_blocked_without_approval(env):
    planner = FakePlanner(
        [
            action("browser_click", text="Pay now"),
            action("finish", summary="Paid."),
        ]
    )
    interpreter = FakeInterpreter(goal="Click the big button on the page", category="browser")
    engine = RecordingEngine()
    orch = make_orchestrator(env, planner=planner, interpreter=interpreter, engine=engine)
    events = collect_events(orch)

    result = orch.run_task("Open the shop page and click the big button")

    assert result["status"] == "blocked"
    assert engine.calls == []
    kinds = event_kinds(events)
    assert "blocked" in kinds
    assert "approval_required" not in kinds
    assert len(planner.actions) == 1  # the finish action was never requested


# ---------------------------------------------------------------------------
# Recovery
# ---------------------------------------------------------------------------
def test_replan_after_repeated_failure(env):
    failing = action("focus_window", target="Missing Window")
    planner = FakePlanner(
        [
            failing,
            failing,
            action("finish", summary="Done after replanning."),
        ]
    )
    interpreter = FakeInterpreter(goal="Focus the missing window")
    engine = RecordingEngine(
        responder=lambda act: ActionResult(success=False, error="Something unexpected broke.")
    )
    orch = make_orchestrator(env, planner=planner, interpreter=interpreter, engine=engine)
    events = collect_events(orch)

    result = orch.run_task("Focus the missing window")

    assert planner.replan_calls and len(planner.replan_calls) == 1
    assert len(engine.calls) == 2
    assert result["status"] == "completed"
    decisions = [e["decision"] for e in events if e["kind"] == "recovery"]
    assert decisions == ["retry", "replan"]


def test_abort_after_three_consecutive_failures(env):
    failing = action("focus_window", target="Missing Window")
    planner = FakePlanner([failing, failing, failing, action("finish")])
    interpreter = FakeInterpreter(goal="Focus the missing window")
    engine = RecordingEngine(
        responder=lambda act: ActionResult(success=False, error="Something unexpected broke.")
    )
    orch = make_orchestrator(env, planner=planner, interpreter=interpreter, engine=engine)

    result = orch.run_task("Focus the missing window")

    assert result["status"] == "failed"
    assert len(engine.calls) == 3
    assert len(planner.replan_calls) == 1
    assert "repeated failures" in result["summary"].lower()


# ---------------------------------------------------------------------------
# Emergency stop
# ---------------------------------------------------------------------------
def test_emergency_stop_during_action_halts_task(env):
    def responder(act):
        EMERGENCY_STOP.trigger("test")
        return ActionResult(success=False, error="Emergency stop is active. No action was executed.")

    planner = FakePlanner([action("wait", seconds=1), action("finish")])
    interpreter = FakeInterpreter(goal="Wait a moment")
    engine = RecordingEngine(responder=responder)
    orch = make_orchestrator(env, planner=planner, interpreter=interpreter, engine=engine)

    result = orch.run_task("Wait a moment")

    assert result["status"] == "stopped"
    assert len(engine.calls) == 1
    assert planner.next_action_calls == 1


def test_emergency_stop_before_task_prevents_anything(env):
    EMERGENCY_STOP.trigger("test")
    interpreter = FakeInterpreter(goal="Anything")
    engine = RecordingEngine()
    orch = make_orchestrator(env, interpreter=interpreter, engine=engine)

    result = orch.run_task("Open Notepad")

    assert result["status"] == "stopped"
    assert interpreter.calls == []
    assert engine.calls == []


# ---------------------------------------------------------------------------
# Pause and resume
# ---------------------------------------------------------------------------
def test_pause_and_resume(env):
    started = threading.Event()
    finished = threading.Event()
    events: list[dict] = []

    def responder(act):
        started.set()
        time.sleep(0.3)
        return ActionResult(success=True, message="Waited.")

    planner = FakePlanner([action("wait", seconds=1), action("finish", summary="All done.")])
    interpreter = FakeInterpreter(goal="Wait a moment")
    engine = RecordingEngine(responder=responder)
    orch = make_orchestrator(env, planner=planner, interpreter=interpreter, engine=engine)

    def sink(event):
        events.append(event)
        if event.get("kind") == "finished":
            finished.set()

    orch.subscribe(sink)
    orch.start_task("Wait a moment")
    try:
        assert started.wait(5.0), "first action never started"
        orch.pause()
        assert _wait_until(
            lambda: any(e["kind"] == "status" and e.get("status") == "paused" for e in events), 5.0
        ), "task did not report paused"
        assert not finished.is_set()
        assert orch.is_paused is True

        orch.resume()
        assert finished.wait(5.0), "task did not finish after resume"
    finally:
        if not finished.is_set():
            orch.stop_task()
            finished.wait(5.0)

    assert any(e["kind"] == "status" and e.get("message") == "Task resumed." for e in events)
    final = [e for e in events if e["kind"] == "finished"][-1]
    assert final["status"] == "completed"


# ---------------------------------------------------------------------------
# Asking the user
# ---------------------------------------------------------------------------
def test_ask_user_answer_is_passed_to_next_step(env):
    planner = CapturingPlanner(
        [
            action("ask_user", question="Which file should I open?"),
            action("finish", summary="Named the file."),
        ]
    )
    interpreter = FakeInterpreter(goal="Open the right notes file")
    engine = RecordingEngine()
    orch = make_orchestrator(
        env,
        planner=planner,
        interpreter=interpreter,
        engine=engine,
        question_handler=lambda question: "notes.txt",
    )
    events = collect_events(orch)

    result = orch.run_task("Open the right notes file")

    assert result["status"] == "completed"
    assert engine.calls == []
    # Second next_action call receives the answer in user_answers_text.
    assert any("notes.txt" in text for text in planner.answers[1:])
    task = env.history.get_task(result["task_id"])
    assert any("Asked the user" in s["summary"] for s in task["steps"])
    assert any(e["kind"] == "action_result" and e.get("success") for e in events)


# ---------------------------------------------------------------------------
# Screenshot consent
# ---------------------------------------------------------------------------
class _FakeCapturer:
    def __init__(self, sentinel):
        self.sentinel = sentinel
        self.calls: list[int] = []

    def capture_window(self, hwnd, **kwargs):
        self.calls.append(hwnd)
        return self.sentinel


def _fake_window():
    return WindowInfo(
        hwnd=4242,
        title="Demo App - Editor",
        class_name="DemoClass",
        pid=1,
        process_name="demo.exe",
        left=10,
        top=10,
        right=810,
        bottom=610,
    )


def _run_screenshot_task(env, monkeypatch, approved):
    sentinel = object()
    capturer = _FakeCapturer(sentinel)
    window = _fake_window()
    monkeypatch.setattr("computer.window_manager.get_active_window", lambda: window)
    monkeypatch.setattr("computer.window_manager.enumerate_windows", lambda *a, **k: [window])
    monkeypatch.setattr("agent.orchestrator.wm.get_active_window", lambda: window)
    monkeypatch.setattr("agent.orchestrator.wm.enumerate_windows", lambda *a, **k: [window])

    requests: list[dict] = []

    def consent(request):
        requests.append(request)
        return approved

    planner = FakePlanner([action("ui_click", name="Next"), action("finish", summary="Clicked Next.")])
    interpreter = FakeInterpreter(goal="Click next", involves_ui=True, category="ui")
    orch = make_orchestrator(
        env,
        planner=planner,
        interpreter=interpreter,
        engine=RecordingEngine(),
        capturer=capturer,
        consent_handler=consent,
    )
    result = orch.run_task("Click the Next button")
    return result, planner, requests, sentinel, capturer


def test_screenshot_requires_consent_each_time_and_is_sent_when_approved(env, monkeypatch):
    result, planner, requests, sentinel, capturer = _run_screenshot_task(env, monkeypatch, approved=True)

    assert result["status"] == "completed"
    assert len(requests) == 1
    assert requests[0]["hwnd"] == 4242
    assert requests[0]["image"] is sentinel
    assert capturer.calls == [4242]
    # First observation is text-only; the visual observation after the UI click is approved.
    assert planner.screenshots[0] is None
    assert planner.screenshots[1] is sentinel


def test_screenshot_allow_for_task_skips_later_requests(env, monkeypatch):
    sentinel = object()
    capturer = _FakeCapturer(sentinel)
    window = _fake_window()
    monkeypatch.setattr("agent.orchestrator.wm.get_active_window", lambda: window)
    monkeypatch.setattr("agent.orchestrator.wm.enumerate_windows", lambda *a, **k: [window])

    requests: list[dict] = []
    planner = FakePlanner(
        [
            action("ui_click", name="Next"),
            action("ui_click", name="Back"),
            action("finish", summary="Done."),
        ]
    )
    interpreter = FakeInterpreter(goal="Use the demo app", involves_ui=True, category="ui")
    orch = make_orchestrator(env, planner=planner, interpreter=interpreter, engine=RecordingEngine(), capturer=capturer)

    def on_event(ev):
        if ev.get("kind") == "screenshot_consent_required":
            requests.append(ev)
            orch.submit_screenshot_consent(ev["request_id"], True, allow_for_task=True)

    orch.subscribe(on_event)
    result = orch.run_task("Click Next and Back")

    assert result["status"] == "completed"
    assert len(requests) == 1
    assert planner.screenshots[1] is sentinel
    assert planner.screenshots[2] is sentinel
    # A new task asks for consent again.
    orch._reset_controls()
    assert orch._screenshot_allow_all is False


def test_screenshot_is_not_sent_when_consent_is_denied(env, monkeypatch):
    result, planner, requests, sentinel, capturer = _run_screenshot_task(env, monkeypatch, approved=False)

    assert result["status"] == "completed"
    assert len(requests) == 1
    assert planner.screenshots[0] is None
    assert planner.screenshots[1] is None
    # The model is told that no screenshot was allowed.
    assert any("did not allow sending a screenshot" in obs for obs in planner.observations[1:])


# ---------------------------------------------------------------------------
# Completion verification
# ---------------------------------------------------------------------------
def test_finish_with_incomplete_goal_fails_after_second_attempt(env):
    planner = FakePlanner(
        [
            action("wait", seconds=1),
            action("finish", summary="I think it is done."),
            action("finish", summary="It is done."),
        ],
        complete=False,
    )
    interpreter = FakeInterpreter(goal="Do the whole thing")
    engine = RecordingEngine()
    orch = make_orchestrator(env, planner=planner, interpreter=interpreter, engine=engine)
    events = collect_events(orch)

    result = orch.run_task("Do the whole thing")

    assert result["status"] == "failed"
    assert "could not confirm" in result["summary"].lower()
    assert any("verifier" in note.lower() for note in planner.notes), planner.notes
    assert any(e["kind"] == "verification" and e.get("complete") is False for e in events)
    assert len(engine.calls) == 1
