"""User preferences stored in SQLite.

Security-critical switches are not user settings. Payment blocking, the
emergency stop and approval binding cannot be changed here.
"""
from __future__ import annotations

from typing import Any

from storage.database import Database

# Only these keys can be written through the settings manager.
WRITABLE_KEYS = {
    "confirm_yellow",     # ask before YELLOW actions (overwrite, move, rename, close)
    "retention_days",     # history retention
    "last_model",         # last Gemini model that worked
    "window_geometry",    # saved window size (base64, optional)
    "speed_mode",         # fast, balanced or careful
    "takeover_pause",     # pause when the user moves the mouse or types
    "voice_replies",      # read the final answer aloud
    "plan_only",          # show the plan and execute nothing
}

DEFAULTS: dict[str, Any] = {
    "confirm_yellow": True,
    "retention_days": 30,
    "last_model": "",
    "speed_mode": "balanced",
    "takeover_pause": True,
    "voice_replies": False,
    "plan_only": False,
}
SPEED_MODES = ("fast", "balanced", "careful")

# Names that look like security switches and must never be accepted.
_FORBIDDEN_PREFIXES = ("payment", "emergency", "safety", "blocker", "approval_ttl", "allow_")


class SettingsManager:
    def __init__(self, db: Database) -> None:
        self.db = db
        self._cache: dict[str, Any] = {}
        self._load()

    def _load(self) -> None:
        self._cache = dict(DEFAULTS)
        for row in self.db.query("SELECT key, value FROM settings"):
            if row["key"] in WRITABLE_KEYS:
                self._cache[row["key"]] = self._decode(row["value"])

    @staticmethod
    def _decode(raw: str) -> Any:
        import json

        try:
            return json.loads(raw)
        except Exception:
            return raw

    def get(self, key: str, default: Any = None) -> Any:
        return self._cache.get(key, default)

    def get_bool(self, key: str, default: bool = False) -> bool:
        value = self._cache.get(key, default)
        if isinstance(value, str):
            return value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value)

    def set(self, key: str, value: Any) -> bool:
        """Persist a user preference. Unknown or security keys are rejected."""
        import json

        if key not in WRITABLE_KEYS or key.startswith(_FORBIDDEN_PREFIXES):
            return False
        if key in ("confirm_yellow", "takeover_pause", "voice_replies", "plan_only"):
            value = bool(value)
        elif key == "retention_days":
            try:
                value = max(0, min(3650, int(value)))
            except (TypeError, ValueError):
                return False
        elif key == "speed_mode":
            value = str(value).strip().lower()
            if value not in SPEED_MODES:
                return False
        self._cache[key] = value
        self.db.execute(
            "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value)),
        )
        return True

    def all(self) -> dict[str, Any]:
        return dict(self._cache)

    def public_view(self) -> dict[str, Any]:
        """Values safe to show in the UI, including locked safety facts."""
        view = dict(self._cache)
        view["payment_blocker"] = "always_on"
        view["payment_blocker_can_be_disabled"] = False
        return view
