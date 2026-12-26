"""Saved teach-mode playbooks (small JSON file in the data folder)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

MAX_STEPS = 200
MAX_TEXT = 2000
_BUTTONS = {"left", "right", "middle"}


def clean_steps(steps: Any) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    for step in list(steps or [])[:MAX_STEPS]:
        if not isinstance(step, dict):
            continue
        kind = str(step.get("kind", ""))
        if kind == "click":
            button = str(step.get("button", "left"))
            cleaned.append(
                {
                    "kind": "click",
                    "window": str(step.get("window", ""))[:80],
                    "x": int(step.get("x", 0)),
                    "y": int(step.get("y", 0)),
                    "button": button if button in _BUTTONS else "left",
                }
            )
        elif kind == "text" and str(step.get("text", "")):
            cleaned.append({"kind": "text", "text": str(step.get("text", ""))[:MAX_TEXT]})
        elif kind == "keys" and str(step.get("keys", "")).strip():
            cleaned.append({"kind": "keys", "keys": str(step.get("keys", "")).strip()[:40]})
    return cleaned


class PlaybookStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return []
        items = data.get("playbooks") if isinstance(data, dict) else data
        result: list[dict[str, Any]] = []
        for item in list(items or []):
            if isinstance(item, dict) and str(item.get("name", "")).strip():
                result.append(
                    {"name": str(item["name"]).strip(), "steps": clean_steps(item.get("steps", []))}
                )
        return result

    def _write(self, items: list[dict[str, Any]]) -> None:
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps({"playbooks": items}, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def save(self, name: str, steps: Any) -> dict[str, Any]:
        clean_name = " ".join(str(name or "").split())[:60]
        if not clean_name:
            raise ValueError("A playbook needs a name.")
        cleaned = clean_steps(steps)
        if not cleaned:
            raise ValueError("The playbook has no steps.")
        items = [item for item in self._load() if item["name"].lower() != clean_name.lower()]
        items.append({"name": clean_name, "steps": cleaned})
        items.sort(key=lambda item: item["name"].lower())
        self._write(items)
        return {"name": clean_name, "steps": cleaned}

    def list(self) -> list[dict[str, Any]]:
        return sorted(self._load(), key=lambda item: item["name"].lower())

    def names(self) -> list[str]:
        return [item["name"] for item in self.list()]

    def get(self, name: str) -> dict[str, Any] | None:
        wanted = " ".join(str(name or "").split()).lower()
        if not wanted:
            return None
        items = self._load()
        for item in items:
            if item["name"].lower() == wanted:
                return item
        matches = [item for item in items if wanted in item["name"].lower()]
        return matches[0] if len(matches) == 1 else None

    def delete(self, name: str) -> bool:
        item = self.get(name)
        if item is None:
            return False
        remaining = [p for p in self._load() if p["name"].lower() != item["name"].lower()]
        self._write(remaining)
        return True


def describe_steps(steps: list[dict[str, Any]], limit: int = 12) -> str:
    lines: list[str] = []
    for step in steps[:limit]:
        kind = step.get("kind")
        if kind == "click":
            lines.append(f"click {step.get('button', 'left')} at ({step.get('x')}, {step.get('y')}) in '{step.get('window', '')[:40]}'")
        elif kind == "text":
            text = str(step.get("text", ""))
            preview = text if len(text) <= 60 else text[:57] + "..."
            lines.append(f'type "{preview}"')
        elif kind == "keys":
            lines.append(f"press {step.get('keys', '')}")
    if len(steps) > limit:
        lines.append(f"... and {len(steps) - limit} more step(s)")
    return "\n".join(lines)
