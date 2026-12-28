"""Storage tests: SQLite history, settings, artifacts and retention."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from PIL import Image

from storage.artifact_manager import ArtifactManager
from storage.database import Database
from storage.history_manager import HistoryManager, sanitize_text
from storage.settings_manager import SettingsManager


def test_database_creates_schema(tmp_path):
    db = Database(tmp_path / "a.db")
    tables = {r["name"] for r in db.query("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"tasks", "steps", "approvals", "settings"} <= tables
    db.close()


def test_history_task_lifecycle(env):
    history = env.history
    task_id = history.create_task("Create a spreadsheet of expenses")
    history.update_task(task_id, goal="Create expenses.xlsx", steps_total=3)
    history.add_step(
        task_id, step_no=1, action_type="create_spreadsheet", description="Create spreadsheet",
        risk="green", success=True, verified=True, summary="Created Excel workbook.",
    )
    history.finish_task(task_id, "completed", summary="Created expenses.xlsx.", result="ok")

    task = history.get_task(task_id)
    assert task["status"] == "completed"
    assert task["goal"] == "Create expenses.xlsx"
    assert task["steps_total"] == 3
    assert len(task["steps"]) == 1
    assert task["steps"][0]["success"] == 1
    assert task["finished_at"]

    listed = history.list_tasks()
    assert listed and listed[0].id == task_id
    assert history.list_tasks("expenses")[0].id == task_id
    assert history.list_tasks("no-such-words") == []

    export = json.loads(history.export_json([task_id]))
    assert export["app"] == "Auren"
    assert export["tasks"][0]["steps"][0]["action_type"] == "create_spreadsheet"
    assert "signature" not in json.dumps(export)

    assert history.delete_task(task_id) is True
    assert history.get_task(task_id) is None


def test_history_clear_and_retention(env):
    history = env.history
    old_id = history.create_task("Old task")
    history.finish_task(old_id, "completed", summary="done")
    old_time = (datetime.now(timezone.utc) - timedelta(days=60)).isoformat(timespec="seconds")
    env.db.execute("UPDATE tasks SET created_at = ? WHERE id = ?", (old_time, old_id))

    running_id = history.create_task("Long running task")
    history.update_task(running_id, status="running")
    env.db.execute("UPDATE tasks SET created_at = ? WHERE id = ?", (old_time, running_id))

    current_id = history.create_task("Current task")
    history.finish_task(current_id, "completed", summary="done")

    removed = history.apply_retention()
    assert removed == 1
    assert history.get_task(old_id) is None
    assert history.get_task(running_id) is not None  # active tasks are kept
    assert history.get_task(current_id) is not None

    history.clear_history()
    assert history.list_tasks() == []


def test_history_redacts_secrets_and_caps_length():
    fake_key = "AIza" + "x" * 30
    fake_openai = "sk-" + "y" * 24
    text = f"key {fake_key} and {fake_openai} " + "a" * 2000
    clean = sanitize_text(text)
    assert fake_key not in clean
    assert fake_openai not in clean
    assert "[redacted]" in clean
    assert len(clean) <= 800

    task_id_text = sanitize_text("password=hunter2 " + fake_key)
    assert "hunter2" in task_id_text or "[redacted]" in task_id_text
    assert fake_key not in task_id_text


def test_settings_defaults_and_persistence(tmp_path):
    db = Database(tmp_path / "s.db")
    settings = SettingsManager(db)
    assert settings.get("confirm_yellow") is True
    assert settings.get_bool("confirm_yellow") is True
    assert settings.set("confirm_yellow", False) is True
    assert settings.get_bool("confirm_yellow") is False
    assert settings.set("retention_days", 5000) is True
    assert settings.get("retention_days") == 3650
    assert settings.set("retention_days", "abc") is False
    assert settings.set("retention_days", -5) is True
    assert settings.get("retention_days") == 0

    reloaded = SettingsManager(db)
    assert reloaded.get_bool("confirm_yellow") is False
    assert reloaded.get("retention_days") == 0
    assert set(reloaded.all().keys()) == {
        "confirm_yellow",
        "retention_days",
        "last_model",
        "speed_mode",
        "takeover_pause",
        "voice_replies",
        "plan_only",
    }
    db.close()


def test_settings_reject_unknown_and_security_keys(tmp_path):
    db = Database(tmp_path / "s.db")
    settings = SettingsManager(db)
    for key in ("payment_blocker_enabled", "emergency_stop_bypass", "safety_level", "allow_payment", "unknown"):
        assert settings.set(key, True) is False
    assert settings.get("payment_blocker_enabled") is None
    public = settings.public_view()
    assert public["payment_blocker"] == "always_on"
    assert public["payment_blocker_can_be_disabled"] is False
    db.close()


def test_artifacts_store_text_and_images(tmp_path):
    manager = ArtifactManager(tmp_path)
    text_path = manager.save_text("hello artifact", name="note")
    assert text_path.is_file()
    assert text_path.read_text(encoding="utf-8") == "hello artifact"

    image = Image.new("RGB", (40, 30), (10, 20, 30))
    image_path = manager.save_image(image, name="../evil name")
    assert image_path.is_file()
    assert image_path.parent == manager.root
    assert ".." not in image_path.name

    listed = manager.list_artifacts()
    assert text_path in listed and image_path in listed
    assert manager.delete_older_than(0) == 0
    assert manager.delete_older_than(30) == 0
