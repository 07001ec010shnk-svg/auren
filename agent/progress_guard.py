"""Progress guard: detect loops and stuck screens, and stop them early.

The guard works on local facts only (action history and observation
fingerprints). It does not trust the model to notice that nothing changes.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from models.actions import Action, ActionType

# Actions that must change what is on the screen. Repeating the same one
# several times with the same parameters is almost always a loop.
_REPEAT_CHECKED = {
    ActionType.PRESS_KEYS,
    ActionType.CLICK,
    ActionType.UI_CLICK,
    ActionType.TYPE_TEXT,
    ActionType.OPEN_APP,
    ActionType.BROWSER_NAVIGATE,
    ActionType.BROWSER_CLICK,
    ActionType.BROWSER_FILL,
    ActionType.RUN_PLAYBOOK,
    ActionType.WHATSAPP_SEND,
    ActionType.EMAIL_SEND,
}


@dataclass
class GuardVerdict:
    level: str = "ok"  # "ok" | "nudge" | "block" | "stop"
    reason: str = ""
    hint: str = ""


class ProgressGuard:
    """Watches for repeated actions and unchanged observations."""

    def __init__(
        self,
        *,
        max_same_action: int = 2,
        max_unchanged: int = 3,
        max_screenshots: int = 3,
    ) -> None:
        self.max_same_action = max(2, int(max_same_action))
        self.max_unchanged = max(2, int(max_unchanged))
        self.max_screenshots = max(1, int(max_screenshots))
        self.screenshot_actions = 0
        self._last_fingerprint = ""
        self._unchanged = 0
        self._nudged_signatures: set[str] = set()
        self._stall_stopped = False

    # ---- observation ------------------------------------------------------
    @staticmethod
    def fingerprint(observation: str, screenshot: Any = None) -> str:
        digest = hashlib.sha1()
        # The clock changes every minute; it must not look like screen progress.
        lines = [
            line for line in str(observation or "").splitlines() if not line.startswith("Current date and time:")
        ]
        digest.update(" ".join(" ".join(lines).split()).encode("utf-8", "ignore"))
        if screenshot is not None:
            try:
                small = screenshot.convert("L").resize((32, 32))
                digest.update(small.tobytes())
            except Exception:
                pass
        return digest.hexdigest()

    def observe(self, observation: str, screenshot: Any = None, track: bool = True) -> GuardVerdict:
        """Compare the new observation with the previous one.

        ``track`` is False for tasks that do not drive the screen (file work),
        so a quiet desktop does not count as a stall.
        """
        current = self.fingerprint(observation, screenshot)
        if not track:
            self._unchanged = 0
            self._last_fingerprint = current
            return GuardVerdict()
        if self._last_fingerprint and current == self._last_fingerprint:
            self._unchanged += 1
        else:
            self._unchanged = 0
        self._last_fingerprint = current
        if self._unchanged >= self.max_unchanged + 2:
            self._stall_stopped = True
            return GuardVerdict(
                "stop",
                f"The screen did not change for {self._unchanged} steps in a row.",
                "Stop and report what is on the screen now. Do not refresh or retry again.",
            )
        if self._unchanged == self.max_unchanged:
            return GuardVerdict(
                "nudge",
                f"The screen did not change for {self._unchanged} steps.",
                "Do not repeat the last action or refresh the page. Use the information you can see now "
                "to continue or finish with an honest answer.",
            )
        return GuardVerdict()

    # ---- actions ----------------------------------------------------------
    def before_action(self, action: Action) -> GuardVerdict:
        if action.type == ActionType.SCREENSHOT and self.screenshot_actions >= self.max_screenshots:
            return GuardVerdict(
                "block",
                f"Auren already used {self.screenshot_actions} screenshot actions in this task.",
                "Do not choose the screenshot action again. A screenshot is attached automatically after "
                "actions. Read the current observation or finish with what you see.",
            )
        return GuardVerdict()

    def after_action(
        self,
        action: Action,
        success: bool,
        signature_counts: dict[str, int],
    ) -> GuardVerdict:
        if action.type == ActionType.SCREENSHOT:
            self.screenshot_actions += 1
            return GuardVerdict()
        if not success or action.type not in _REPEAT_CHECKED:
            return GuardVerdict()
        count = int(signature_counts.get(action.signature(), 0))
        if count < self.max_same_action:
            return GuardVerdict()
        if count >= self.max_same_action + 1:
            return GuardVerdict(
                "stop",
                f"The same action was repeated {count} times: {action.describe()[:70]}.",
                "Stop and report the current state. Do not run the same action again.",
            )
        signature = action.signature()
        if signature not in self._nudged_signatures:
            self._nudged_signatures.add(signature)
            return GuardVerdict(
                "nudge",
                f"The same action already ran {count} times: {action.describe()[:70]}.",
                "Never repeat the same action again. Choose a different method, or finish and explain "
                "what is on the screen now.",
            )
        return GuardVerdict()

    def screenshot_cap_reached(self) -> bool:
        return self.screenshot_actions >= self.max_screenshots
