"""Strict action schema. Gemini output is parsed into these models and is
always re-validated by the local policy engine before anything runs."""
from __future__ import annotations

import hashlib
import json
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ActionType(str, Enum):
    # Applications and windows
    OPEN_APP = "open_app"
    CLOSE_APP = "close_app"
    FOCUS_WINDOW = "focus_window"
    LIST_WINDOWS = "list_windows"
    SCREENSHOT = "screenshot"
    # Keyboard, mouse and UI Automation
    UI_CLICK = "ui_click"
    CLICK = "click"
    TYPE_TEXT = "type_text"
    PRESS_KEYS = "press_keys"
    SCROLL = "scroll"
    WAIT = "wait"
    # Files and documents
    FIND_FILES = "find_files"
    LIST_DIR = "list_dir"
    FOLDER_SIZES = "folder_sizes"
    READ_DOCUMENT = "read_document"
    WRITE_FILE = "write_file"
    CREATE_DOCUMENT = "create_document"
    CREATE_SPREADSHEET = "create_spreadsheet"
    CREATE_FOLDER = "create_folder"
    MOVE_FILE = "move_file"
    RENAME_FILE = "rename_file"
    DELETE_FILE = "delete_file"
    # Coding workspace
    SEARCH_CODE = "search_code"
    READ_CODE_FILE = "read_code_file"
    WRITE_CODE_FILE = "write_code_file"
    RUN_COMMAND = "run_command"
    # Browser
    OPEN_URL = "open_url"
    BROWSER_SEARCH = "browser_search"
    BROWSER_NAVIGATE = "browser_navigate"
    BROWSER_READ = "browser_read"
    BROWSER_CLICK = "browser_click"
    BROWSER_FILL = "browser_fill"
    # Read-only web scraping (Crawl4AI)
    CRAWL_PAGE = "crawl_page"
    CRAWL_SITE = "crawl_site"
    # External communications
    WHATSAPP_FIND = "whatsapp_find"
    WHATSAPP_SEND = "whatsapp_send"
    EMAIL_SEND = "email_send"
    # Teach mode playbooks
    RUN_PLAYBOOK = "run_playbook"
    # Agent control
    ASK_USER = "ask_user"
    FINISH = "finish"
    # Permanently blocked
    SUBMIT_PAYMENT = "submit_payment"


def _check_json_primitive(value: Any, depth: int = 0) -> None:
    if depth > 6:
        raise ValueError("params are nested too deeply")
    if value is None or isinstance(value, (str, int, float, bool)):
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _check_json_primitive(item, depth + 1)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("params keys must be strings")
            _check_json_primitive(item, depth + 1)
        return
    raise ValueError(f"unsupported value type in params: {type(value).__name__}")


class Action(BaseModel):
    """One concrete step that Auren can execute."""

    model_config = ConfigDict(extra="forbid")

    type: ActionType
    reason: str = ""
    target: str = ""
    params: dict[str, Any] = Field(default_factory=dict)

    @field_validator("params")
    @classmethod
    def _validate_params(cls, value: dict[str, Any]) -> dict[str, Any]:
        _check_json_primitive(value)
        return value

    def signature(self) -> str:
        canonical = json.dumps(
            {"type": self.type.value, "target": self.target, "params": self.params},
            sort_keys=True,
            ensure_ascii=False,
            default=str,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def describe(self) -> str:
        """Short human-readable description for UI and logs."""
        p = self.params
        t = self.type
        if t == ActionType.OPEN_APP:
            return f"Open {self.target}"
        if t == ActionType.CLOSE_APP:
            return f"Close {self.target}"
        if t == ActionType.FOCUS_WINDOW:
            return f"Focus window '{self.target}'"
        if t == ActionType.TYPE_TEXT:
            text = str(p.get("text", ""))
            preview = text if len(text) <= 80 else text[:77] + "..."
            return f'Type "{preview}"'
        if t == ActionType.PRESS_KEYS:
            return f"Press keys {p.get('keys', '')}"
        if t == ActionType.WHATSAPP_SEND:
            return f"WhatsApp message to {p.get('contact', self.target)}"
        if t == ActionType.EMAIL_SEND:
            return f"Email to {p.get('to', self.target)}"
        if t == ActionType.CREATE_SPREADSHEET:
            return f"Create spreadsheet {p.get('path', '')}"
        if t == ActionType.CREATE_DOCUMENT:
            return f"Create document {p.get('path', '')}"
        if t == ActionType.RUN_PLAYBOOK:
            return f"Run saved playbook '{p.get('name', self.target)}"[:80]
        if t == ActionType.FOLDER_SIZES:
            return f"Measure folder sizes in {p.get('path', self.target) or 'folder'}"
        if t == ActionType.SEARCH_CODE:
            return f"Search code for '{p.get('query', self.target)}"[:80]
        if t == ActionType.READ_CODE_FILE:
            return f"Read {p.get('path', self.target)}"
        if t == ActionType.WRITE_CODE_FILE:
            return f"Edit {p.get('path', self.target)}"
        if t == ActionType.RUN_COMMAND:
            return f"Run command: {p.get('command', '')}"[:120]
        if t == ActionType.FINISH:
            return "Finish task"
        parts = [t.value]
        if self.target:
            parts.append(f"target={self.target}")
        return " ".join(parts)


class ActionResult(BaseModel):
    """Outcome of running one action."""

    success: bool
    message: str = ""
    data: dict[str, Any] = Field(default_factory=dict)
    observation: str = ""
    error: str = ""

    def summary(self, limit: int = 600) -> str:
        text = self.error if not self.success else self.message
        if self.observation:
            text = f"{text} | {self.observation}" if text else self.observation
        return text[:limit]
