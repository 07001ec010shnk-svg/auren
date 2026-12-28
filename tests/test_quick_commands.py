"""Local quick commands: exact phrases run through the safety gate with no AI."""
from __future__ import annotations

from agent.quick_commands import match_quick_command
from computer import keyboard
from models.actions import ActionType
from safety.emergency_stop import EMERGENCY_STOP
from tests.conftest import FakeInterpreter, RecordingEngine, collect_events, event_kinds, make_orchestrator


def test_quick_commands_match_exact_phrases_only():
    assert match_quick_command("Open Notepad.").type == ActionType.OPEN_APP
    assert match_quick_command("Open Notepad.").target == "Notepad"
    scroll = match_quick_command("  scroll   down ")
    assert scroll.type == ActionType.SCROLL and scroll.params["amount"] == 3
    keys = match_quick_command("mute")
    assert keys.type == ActionType.PRESS_KEYS and keys.params["keys"] == "volumemute"
    assert match_quick_command("open notepad and type hello") is None
    assert match_quick_command("") is None
    # The media key names used by the commands are valid press_keys names.
    assert keyboard.parse_combo("volumemute") == [0xAD]
    assert keyboard.parse_combo("volumeup") == [0xAF]
    assert keyboard.parse_combo("volumedown") == [0xAE]


def test_quick_command_runs_without_ai(env):
    interpreter = FakeInterpreter(goal="should not be called")
    engine = RecordingEngine()
    orch = make_orchestrator(env, interpreter=interpreter, engine=engine)
    events = collect_events(orch)

    result = orch.run_task("open notepad")

    assert result["status"] == "completed"
    assert interpreter.calls == []
    assert len(engine.calls) == 1
    assert engine.calls[0].type == ActionType.OPEN_APP
    assert engine.calls[0].target == "Notepad"
    assert "action_result" in event_kinds(events)


def test_quick_command_respects_emergency_stop(env):
    EMERGENCY_STOP.trigger("test")
    engine = RecordingEngine()
    orch = make_orchestrator(env, engine=engine)

    result = orch.run_task("open notepad")

    assert result["status"] == "stopped"
    assert engine.calls == []
