import sys

import pytest

from agent.execution_engine import ExecutionEngine
from computer import code_workspace
from computer.code_workspace import CodeWorkspaceError
from models.actions import Action, ActionType
from models.approvals import RiskLevel
from safety.action_classifier import ActionClassifier


def test_search_and_read_code_file(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    (project / "app.py").write_text("def greet():\n    return 'hello'\n", encoding="utf-8")
    (project / "notes.bin").write_bytes(b"\x00\x01hello")
    found = code_workspace.search_code("hello", directory=str(project))
    assert len(found["matches"]) == 1
    assert found["matches"][0]["line"] == 2
    info = code_workspace.read_code_file(str(project / "app.py"))
    assert info["total_lines"] == 2
    assert "1 | def greet():" in info["text"]
    with pytest.raises(CodeWorkspaceError):
        code_workspace.read_code_file(str(project / "notes.bin"))


def test_write_code_file_preview_and_diff(tmp_path):
    target = tmp_path / "edit.py"
    target.write_text("value = 1\n", encoding="utf-8")
    preview = code_workspace.preview_write(str(target), "value = 2\n")
    assert preview["changed"] and not preview["created"]
    assert "-value = 1" in preview["diff"] and "+value = 2" in preview["diff"]
    assert target.read_text(encoding="utf-8") == "value = 1\n"  # preview writes nothing
    engine = ExecutionEngine()
    result = engine.execute(Action(type=ActionType.WRITE_CODE_FILE, params={"path": str(target), "content": "value = 2\n"}))
    assert result.success and target.read_text(encoding="utf-8") == "value = 2\n"


def test_run_command_returns_output_and_blocks_dangerous(tmp_path):
    engine = ExecutionEngine()
    cmd = f'"{sys.executable}" -c "print(21 * 2)"'
    result = engine.execute(Action(type=ActionType.RUN_COMMAND, params={"command": cmd, "cwd": str(tmp_path)}))
    assert result.success and "42" in result.observation
    for bad in ("format c:", "shutdown /s", "runas /user:admin cmd", "reg delete HKCU\\Software"):
        with pytest.raises(CodeWorkspaceError):
            code_workspace.run_command(bad, cwd=str(tmp_path))


def test_code_action_tiers():
    classifier = ActionClassifier()
    green = classifier.classify(Action(type=ActionType.SEARCH_CODE, params={"query": "x"}))
    assert green.risk == RiskLevel.GREEN and not green.requires_approval
    yellow = classifier.classify(Action(type=ActionType.WRITE_CODE_FILE, params={"path": "a.py", "content": "x"}))
    assert yellow.risk == RiskLevel.YELLOW and yellow.requires_approval
    red = classifier.classify(Action(type=ActionType.RUN_COMMAND, params={"command": "echo hi"}))
    assert red.risk == RiskLevel.RED and red.requires_approval
