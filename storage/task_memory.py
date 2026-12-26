"""Saved notes for finished tasks: steps and issues, kept for later tasks.

Auren writes one small record per finished task to ``task_memory.json`` (read
back by the AI for similar tasks) and appends a readable entry to
``task_memory.md``. This lowers AI load and helps avoid repeated mistakes.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from storage.history_manager import sanitize_text

log = logging.getLogger(__name__)

_STOP_WORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "then", "please",
    "open", "auren", "task", "use", "using", "are", "was", "were", "you", "your",
    "can", "could", "would", "should", "have", "has", "had", "not", "but", "all",
    "any", "one", "two", "its", "it's", "app", "application", "computer",
}


def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {w for w in words if len(w) >= 3 and w not in _STOP_WORDS}


class TaskMemory:
    def __init__(self, path: str | Path, max_entries: int = 200) -> None:
        self.path = Path(path)
        self.md_path = self.path.with_suffix(".md")
        self.max_entries = max(1, int(max_entries))
        self._lock = threading.Lock()

    # ---- storage ----------------------------------------------------------
    def _load(self) -> list[dict[str, Any]]:
        try:
            if not self.path.is_file():
                return []
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            log.debug("Could not read the task memory file", exc_info=True)
            return []

    def _save(self, entries: list[dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(entries[-self.max_entries:], indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    # ---- recording --------------------------------------------------------
    def record(
        self,
        *,
        task_id: int | None,
        description: str,
        goal: str,
        status: str,
        summary: str,
        steps: list[dict[str, Any]],
        issues: list[str],
    ) -> None:
        entry = {
            "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "task_id": task_id,
            "description": sanitize_text(description, 400),
            "goal": sanitize_text(goal, 400),
            "status": sanitize_text(status, 40),
            "summary": sanitize_text(summary, 800),
            "steps": [
                {
                    "step_no": int(s.get("step_no", 0) or 0),
                    "action": sanitize_text(str(s.get("action", "")), 200),
                    "ok": bool(s.get("ok")),
                    "summary": sanitize_text(str(s.get("summary", "")), 300),
                }
                for s in steps[:40]
            ],
            "issues": [sanitize_text(str(i), 300) for i in issues[:20] if str(i).strip()],
        }
        with self._lock:
            try:
                entries = self._load()
                entries.append(entry)
                self._save(entries)
                self._append_markdown(entry)
            except Exception:
                log.warning("Could not save the task memory record", exc_info=True)

    def _append_markdown(self, entry: dict[str, Any]) -> None:
        lines = [
            f"## {entry['time']} - task {entry.get('task_id')} ({entry['status']})",
            f"Task: {entry['description']}",
            f"Result: {entry['summary']}",
            "Steps:",
        ]
        for step in entry["steps"]:
            mark = "OK" if step["ok"] else "FAILED"
            lines.append(f"{step['step_no']}. [{mark}] {step['action']} - {step['summary']}")
        if entry["issues"]:
            lines.append("Issues:")
            lines.extend(f"- {issue}" for issue in entry["issues"])
        lines.append("")
        self.md_path.parent.mkdir(parents=True, exist_ok=True)
        with self.md_path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write("\n".join(lines) + "\n")

    # ---- lookup -----------------------------------------------------------
    def search(self, text: str, limit: int = 3) -> list[dict[str, Any]]:
        wanted = _tokens(text)
        if not wanted:
            return []
        scored: list[tuple[int, int, dict[str, Any]]] = []
        entries = self._load()
        for index, entry in enumerate(entries):
            haystack = _tokens(f"{entry.get('description', '')} {entry.get('goal', '')}")
            score = len(wanted & haystack)
            if score > 0:
                scored.append((score, index, entry))
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [entry for _, _, entry in scored[:limit]]

    def notes_for(self, text: str, limit: int = 3, max_chars: int = 2000) -> str:
        """Readable notes about similar past tasks, for the AI prompt."""
        entries = self.search(text, limit=limit)
        if not entries:
            return ""
        blocks: list[str] = []
        for entry in entries:
            lines = [f'- "{entry.get("description", "")}" ended as {entry.get("status", "")}.']
            if entry.get("summary"):
                lines.append(f"  Result: {entry['summary'][:300]}")
            for step in entry.get("steps", [])[-12:]:
                mark = "OK" if step.get("ok") else "FAILED"
                lines.append(f"  {step.get('step_no')}. [{mark}] {step.get('action', '')[:140]} -> {step.get('summary', '')[:160]}")
            for issue in entry.get("issues", [])[:5]:
                lines.append(f"  Issue: {issue[:200]}")
            blocks.append("\n".join(lines))
        text_out = "\n".join(blocks)
        return text_out[-max_chars:]
