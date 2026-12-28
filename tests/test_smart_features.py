"""Tests for Skydive-style features: loop guard, speed, takeover, voice,
teach-mode playbooks and the live preview."""
from __future__ import annotations

import subprocess
import time
from types import SimpleNamespace

import pytest
from PIL import Image

from agent.execution_engine import ExecutionEngine
from agent.progress_guard import ProgressGuard
from agent.orchestrator import Orchestrator
from computer import voice
from computer import window_manager as wm
from computer.recorder import StepBuilder
from computer.screen_capture import ScreenCapturer
from computer.user_activity import UserActivityMonitor
from computer.voice import VoiceError, clean_for_speech, listen_once
from models.actions import Action, ActionType
from models.approvals import RiskLevel
from safety.action_classifier import ActionClassifier
from storage.playbooks import PlaybookStore, clean_steps, describe_steps
from tests.conftest import (
    FakeInterpreter,
    FakePlanner,
    RecordingEngine,
    action,
    collect_events,
    event_kinds,
    make_orchestrator,
)


def _win_info(hwnd, title, process="demo.exe"):
    return wm.WindowInfo(
        hwnd=hwnd, title=title, class_name="DemoClass", pid=1, process_name=process,
        left=100, top=100, right=900, bottom=700,
    )


# ---------------------------------------------------------------------------
# Progress guard (unit)
# ---------------------------------------------------------------------------
def test_guard_nudges_and_stops_on_repeated_action():
    guard = ProgressGuard()
    press = Action(type=ActionType.PRESS_KEYS, target="Firefox", params={"keys": "f5"})
    counts: dict[str, int] = {}
    verdicts = []
    for _ in range(3):
        counts[press.signature()] = counts.get(press.signature(), 0) + 1
        verdicts.append(guard.after_action(press, True, counts))
    assert verdicts[0].level == "ok"
    assert verdicts[1].level == "nudge"
    assert verdicts[2].level == "stop"
    assert "repeated" in verdicts[2].reason.lower()


def test_guard_ignores_failed_actions_and_focus_changes():
    guard = ProgressGuard()
    focus = Action(type=ActionType.FOCUS_WINDOW, target="Firefox")
    keys = Action(type=ActionType.PRESS_KEYS, target="Firefox", params={"keys": "ctrl+l"})
    counts = {focus.signature(): 9, keys.signature(): 9}
    assert guard.after_action(keys, False, counts).level == "ok"
    assert guard.after_action(focus, True, counts).level == "ok"


def test_guard_detects_unchanged_screen():
    guard = ProgressGuard()
    image = Image.new("RGB", (80, 60), (37, 37, 37))
    image.putpixel((0, 0), (250, 250, 250))
    assert guard.observe("Active window: Inbox", image).level == "ok"
    levels = [guard.observe("Active window: Inbox", image).level for _ in range(5)]
    assert levels[0] == "ok"
    assert levels[1] == "ok"
    assert levels[2] == "nudge"
    assert levels[3] == "ok"
    assert levels[4] == "stop"
    # A changed screen resets the counter.
    changed = image.copy()
    changed.putpixel((1, 0), (0, 0, 0))
    guard2 = ProgressGuard()
    guard2.observe("A", image)
    for _ in range(3):
        guard2.observe("A", image)
    assert guard2.observe("A", changed).level == "ok"


def test_guard_does_not_count_quiet_desktop_for_file_tasks():
    guard = ProgressGuard()
    for _ in range(10):
        assert guard.observe("Active window: None", None, track=False).level == "ok"


def test_guard_blocks_screenshot_actions_after_budget():
    guard = ProgressGuard(max_screenshots=2)
    shot = Action(type=ActionType.SCREENSHOT)
    assert guard.before_action(shot).level == "ok"
    guard.after_action(shot, True, {})
    guard.after_action(shot, True, {})
    blocked = guard.before_action(shot)
    assert blocked.level == "block"
    assert "screenshot" in blocked.reason.lower()


# ---------------------------------------------------------------------------
# Progress guard (orchestrator)
# ---------------------------------------------------------------------------
class _FakeCapturer:
    def __init__(self, sentinel):
        self.sentinel = sentinel
        self.calls: list[int] = []

    def capture_window(self, hwnd, **kwargs):
        self.calls.append(hwnd)
        return self.sentinel


def _ui_env(env, monkeypatch, planner, *, involves_ui=True):
    sentinel = object()
    capturer = _FakeCapturer(sentinel)
    window = _win_info(4242, "Inbox — Mozilla Firefox", "firefox.exe")
    monkeypatch.setattr("agent.orchestrator.wm.get_active_window", lambda: window)
    monkeypatch.setattr("agent.orchestrator.wm.enumerate_windows", lambda *a, **k: [window])
    interpreter = FakeInterpreter(goal="Use Firefox", involves_ui=involves_ui, category="ui")
    orch = make_orchestrator(
        env,
        planner=planner,
        interpreter=interpreter,
        engine=RecordingEngine(),
        capturer=capturer,
        consent_handler=lambda request: True,
    )
    return orch, sentinel


def test_repeated_refresh_stops_the_task_early(env, monkeypatch):
    refresh = action("press_keys", target="Firefox", keys="f5")
    planner = FakePlanner([refresh] * 12)
    orch, _sentinel = _ui_env(env, monkeypatch, planner)
    events = collect_events(orch)

    result = orch.run_task("Open Gmail in Firefox and check today's mail")

    assert result["status"] == "failed"
    assert "loop" in result["summary"].lower()
    assert "repeated" in result["summary"].lower()
    assert planner.next_action_calls <= 4
    assert "progress" in event_kinds(events)


def test_unchanged_screen_stops_the_task_early(env, monkeypatch):
    clicks = [action("ui_click", name=f"Button {i}") for i in range(12)]
    planner = FakePlanner(clicks + [action("finish", summary="Done.")])
    orch, _sentinel = _ui_env(env, monkeypatch, planner)
    events = collect_events(orch)

    result = orch.run_task("Click through the app")

    assert result["status"] == "failed"
    assert "loop" in result["summary"].lower()
    assert "did not change" in result["summary"].lower()
    assert planner.next_action_calls <= 7
    progress = [e for e in events if e.get("kind") == "progress"]
    assert any(e.get("level") == "nudge" for e in progress)


def test_repeated_screenshot_actions_are_blocked(env, monkeypatch):
    planner = FakePlanner([action("screenshot")] * 8 + [action("finish", summary="Done.")])
    orch, _sentinel = _ui_env(env, monkeypatch, planner)
    events = collect_events(orch)

    result = orch.run_task("Look at the window")

    assert result["status"] == "failed"
    assert "loop" in result["summary"].lower()
    assert "screenshot" in result["summary"].lower()
    assert planner.next_action_calls <= 7
    assert "progress" in event_kinds(events)


def test_plan_only_mode_returns_the_plan_without_running_actions(env):
    env.settings.set("plan_only", True)
    planner = FakePlanner([action("press_keys", keys="enter")])
    engine = RecordingEngine()
    orch = make_orchestrator(env, planner=planner, engine=engine)

    result = orch.run_task("Open Notepad and type hi")

    assert result["status"] == "completed"
    assert "Plan only" in result["summary"]
    assert "First milestone" in result["summary"]
    assert engine.calls == []
    assert planner.next_action_calls == 0


def test_speed_mode_setting_changes_pacing(env):
    config = SimpleNamespace(**vars(env.config))
    config.speed_mode = "balanced"
    env.settings.set("speed_mode", "fast")
    orch = Orchestrator(
        config=config,
        history=env.history,
        settings=env.settings,
        engine=RecordingEngine(),
        policy=env.policy,
        interpreter=FakeInterpreter(),
        planner=FakePlanner(),
    )
    assert orch._speed_key() == "fast"
    assert orch._SPEED_PAUSES[orch._speed_key()] == 0.0
    env.settings.set("speed_mode", "careful")
    assert orch._speed_key() == "careful"
    assert env.settings.set("speed_mode", "warp") is False
    assert env.settings.get("speed_mode") == "careful"


class _FakeActivity:
    def __init__(self):
        self.active = False
        self.resets = 0
        self.wait_calls = 0

    def reset(self):
        self.resets += 1

    def is_user_active(self):
        return self.active

    def wait_until_idle(self, should_stop, idle_for=1.2, poll=0.1):
        self.wait_calls += 1
        self.active = False
        return not should_stop()


def test_takeover_pauses_only_while_the_user_is_active(env, monkeypatch):
    activity = _FakeActivity()
    activity.active = True
    planner = FakePlanner([action("ui_click", name="Next"), action("finish", summary="Done.")])
    window = _win_info(4242, "Demo App - Editor")
    monkeypatch.setattr("agent.orchestrator.wm.get_active_window", lambda: window)
    monkeypatch.setattr("agent.orchestrator.wm.enumerate_windows", lambda *a, **k: [window])
    interpreter = FakeInterpreter(goal="Click Next", involves_ui=True, category="ui")
    orch = make_orchestrator(
        env,
        planner=planner,
        interpreter=interpreter,
        engine=RecordingEngine(),
        capturer=_FakeCapturer(object()),
        consent_handler=lambda request: True,
        activity=activity,
    )
    events = collect_events(orch)

    result = orch.run_task("Click next")

    assert result["status"] == "completed"
    assert activity.wait_calls >= 1
    takeover = [e for e in events if e.get("kind") == "takeover"]
    assert takeover and takeover[0]["active"] is True and takeover[-1]["active"] is False


# ---------------------------------------------------------------------------
# Voice helpers
# ---------------------------------------------------------------------------
def test_clean_for_speech_strips_markup_and_links():
    text = clean_for_speech("See https://example.com/x for **details** now", limit=200)
    assert "http" not in text
    assert "*" not in text
    assert "link" in text
    assert clean_for_speech("word " * 200, limit=50).endswith("...")
    assert len(clean_for_speech("word " * 200, limit=50)) <= 50


def test_listen_once_returns_recognized_text(monkeypatch):
    seen: list[list] = []

    def fake_run(cmd, **kwargs):
        seen.append(cmd)
        return SimpleNamespace(returncode=0, stdout="open notepad\n", stderr="")

    monkeypatch.setattr(voice.subprocess, "run", fake_run)
    assert listen_once(timeout=5) == "open notepad"
    assert seen and seen[0][0] == "powershell"


def test_listen_once_reports_errors(monkeypatch):
    monkeypatch.setattr(
        voice.subprocess,
        "run",
        lambda cmd, **kwargs: SimpleNamespace(returncode=1, stdout="", stderr="No speech was recognized."),
    )
    with pytest.raises(VoiceError) as excinfo:
        listen_once(timeout=5)
    assert "not recognized" in str(excinfo.value).lower()

    def timeout_run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, 1)

    monkeypatch.setattr(voice.subprocess, "run", timeout_run)
    with pytest.raises(VoiceError) as excinfo:
        listen_once(timeout=5)
    assert "timed out" in str(excinfo.value).lower()


# ---------------------------------------------------------------------------
# Teach mode: step builder, playbook store, classifier, executor
# ---------------------------------------------------------------------------
def test_step_builder_groups_text_and_keeps_order():
    builder = StepBuilder()
    builder.add_text("h")
    builder.add_text("i")
    builder.add_click("Inbox — Firefox", 10, 20, "left")
    builder.add_text("x")
    builder.add_keys("ctrl+l")
    builder.add_text("y")
    assert builder.result() == [
        {"kind": "text", "text": "hi"},
        {"kind": "click", "window": "Inbox — Firefox", "x": 10, "y": 20, "button": "left"},
        {"kind": "text", "text": "x"},
        {"kind": "keys", "keys": "ctrl+l"},
        {"kind": "text", "text": "y"},
    ]


def test_playbook_store_roundtrip_and_cleanup(tmp_path):
    store = PlaybookStore(tmp_path / "playbooks.json")
    assert store.names() == []
    saved = store.save(
        "Daily mail",
        [
            {"kind": "click", "window": "Inbox", "x": "5", "y": 6, "button": "side"},
            {"kind": "text", "text": "hello"},
            {"kind": "keys", "keys": "enter"},
            {"kind": "unknown", "x": 1},
        ],
    )
    assert saved["name"] == "Daily mail"
    assert saved["steps"][0]["button"] == "left"
    assert len(saved["steps"]) == 3
    assert store.names() == ["Daily mail"]
    assert store.get("daily mail")["name"] == "Daily mail"
    assert store.get("mail")["name"] == "Daily mail"
    assert "click left at (5, 6)" in describe_steps(saved["steps"])
    assert store.delete("Daily mail") is True
    assert store.names() == []
    with pytest.raises(ValueError):
        store.save("", [])
    with pytest.raises(ValueError):
        store.save("Empty", [{"kind": "unknown"}])
    assert clean_steps([{"kind": "text", "text": ""}]) == []


def test_playbook_run_needs_approval():
    decision = ActionClassifier().classify(Action(type=ActionType.RUN_PLAYBOOK, params={"name": "Daily mail"}))
    assert decision.allowed is True
    assert decision.risk == RiskLevel.YELLOW
    assert decision.requires_approval is True


def test_engine_replays_playbook_clicks_text_and_keys(tmp_path, monkeypatch):
    store = PlaybookStore(tmp_path / "playbooks.json")
    store.save(
        "Fill form",
        [
            {"kind": "click", "window": "Demo App - Editor", "x": 50, "y": 60, "button": "left"},
            {"kind": "text", "text": "hello"},
            {"kind": "keys", "keys": "enter"},
        ],
    )
    demo = _win_info(21, "Demo App - Editor")
    auren = _win_info(1, "Auren — Universal AI Computer Operator", "auren.exe")
    active = {"value": auren}
    clicks: list[tuple] = []
    typed: list[str] = []
    keys: list[str] = []
    monkeypatch.setattr(wm, "get_active_window", lambda: active["value"])
    monkeypatch.setattr(wm, "get_window_info", lambda hwnd: {1: auren, 21: demo}.get(hwnd))
    monkeypatch.setattr(
        wm, "find_windows", lambda title_contains=None, **k: [demo] if title_contains and "demo" in title_contains.lower() else []
    )

    def fake_focus(hwnd, wait_seconds=2.0):
        active["value"] = {1: auren, 21: demo}.get(hwnd)
        return active["value"] is not None

    monkeypatch.setattr(wm, "focus_window", fake_focus)
    monkeypatch.setattr("computer.mouse.click", lambda x, y, button="left", double=False: clicks.append((x, y, button)))
    monkeypatch.setattr("computer.keyboard.type_text", typed.append)
    monkeypatch.setattr("computer.keyboard.press_keys", lambda combo, count=1: keys.append(combo))

    engine = ExecutionEngine(playbooks=store)
    result = engine.execute(Action(type=ActionType.RUN_PLAYBOOK, params={"name": "Fill form"}))
    assert result.success, result.error
    assert clicks == [(150, 160, "left")]
    assert typed == ["hello"]
    assert keys == ["enter"]

    monkeypatch.setattr(wm, "find_windows", lambda **k: [])
    missing = engine.execute(Action(type=ActionType.RUN_PLAYBOOK, params={"name": "Fill form"}))
    assert not missing.success
    assert "no open window" in missing.error.lower()
    unknown = engine.execute(Action(type=ActionType.RUN_PLAYBOOK, params={"name": "Other"}))
    assert not unknown.success
    assert "no saved playbook" in unknown.error.lower()


# ---------------------------------------------------------------------------
# Settings, activity monitor and preview capture
# ---------------------------------------------------------------------------
def test_settings_accept_new_preferences_only(env):
    assert env.settings.set("takeover_pause", False) is True
    assert env.settings.get_bool("takeover_pause", True) is False
    assert env.settings.set("voice_replies", True) is True
    assert env.settings.get_bool("voice_replies", False) is True
    assert env.settings.set("speed_mode", "fast") is True
    assert env.settings.get("speed_mode") == "fast"
    assert env.settings.set("allow_payments", True) is False
    assert env.settings.set("payment_blocker", False) is False


def test_activity_monitor_tracks_real_input_state():
    monitor = UserActivityMonitor(idle_window=0.5)
    assert monitor.is_user_active() is False
    monitor._last_event = time.monotonic()
    assert monitor.is_user_active() is True
    monitor.reset()
    assert monitor.is_user_active() is False
    assert monitor.wait_until_idle(lambda: False, idle_for=0.05) is True
    assert monitor.wait_until_idle(lambda: True, idle_for=0.05) is False


def test_live_overlay_shows_and_clears_approval_buttons():
    from PySide6.QtWidgets import QApplication

    from app.overlay import LiveOverlay

    app = QApplication.instance() or QApplication([])
    overlay = LiveOverlay()
    try:
        assert overlay.approval_row.isVisibleTo(overlay) is False
        overlay.set_approval("Send WhatsApp message to Mom", 180)
        assert overlay.approval_row.isVisibleTo(overlay) is True
        assert "Send WhatsApp message to Mom" in overlay.approval_label.text()
        assert "180s" in overlay.approval_label.text()
        overlay.clear_approval()
        assert overlay.approval_row.isVisibleTo(overlay) is False
    finally:
        overlay.deleteLater()
        app.processEvents()


def test_preview_never_focuses_and_skips_private_windows(monkeypatch):
    import PIL.ImageGrab

    capturer = ScreenCapturer()
    private = _win_info(5, "Bank - Net Banking")
    normal = _win_info(6, "Inbox — Firefox", "firefox.exe")

    def fail_focus(*args, **kwargs):
        raise AssertionError("capture_preview must never focus a window")

    monkeypatch.setattr(wm, "focus_window", fail_focus)
    monkeypatch.setattr(wm, "get_window_info", lambda hwnd: private if hwnd == 5 else normal)

    small = Image.new("RGB", (2000, 1000), (20, 30, 40))
    small.putpixel((0, 0), (255, 255, 255))
    monkeypatch.setattr(PIL.ImageGrab, "grab", lambda **kwargs: small.copy())

    assert capturer.capture_preview(5) is None
    preview = capturer.capture_preview(6, max_width=640)
    assert preview is not None
    assert preview.width == 640
    assert preview.height == 320
