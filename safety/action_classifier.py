"""Risk classification of concrete actions (GREEN / YELLOW / RED).

The classifier is independent of the AI. Results from here, not model output,
decide whether an action runs, needs approval, or is blocked.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from models.actions import Action, ActionType
from models.approvals import PolicyDecision, RiskLevel

GREEN_ACTIONS = {
    ActionType.OPEN_APP,
    ActionType.FOCUS_WINDOW,
    ActionType.LIST_WINDOWS,
    ActionType.SCREENSHOT,
    ActionType.WAIT,
    ActionType.FIND_FILES,
    ActionType.LIST_DIR,
    ActionType.FOLDER_SIZES,
    ActionType.SEARCH_CODE,
    ActionType.READ_CODE_FILE,
    ActionType.READ_DOCUMENT,
    ActionType.CREATE_FOLDER,
    ActionType.OPEN_URL,
    ActionType.BROWSER_SEARCH,
    ActionType.BROWSER_NAVIGATE,
    ActionType.BROWSER_READ,
    ActionType.BROWSER_FILL,
    ActionType.CRAWL_PAGE,
    ActionType.CRAWL_SITE,
    ActionType.WHATSAPP_FIND,
    ActionType.ASK_USER,
    ActionType.FINISH,
    ActionType.TYPE_TEXT,
    ActionType.PRESS_KEYS,
    ActionType.CLICK,
    ActionType.UI_CLICK,
    ActionType.BROWSER_CLICK,
    ActionType.SCROLL,
}

YELLOW_ACTIONS = {
    ActionType.CLOSE_APP,
    ActionType.MOVE_FILE,
    ActionType.RENAME_FILE,
}

RED_ACTIONS = {
    ActionType.WHATSAPP_SEND,
    ActionType.EMAIL_SEND,
    ActionType.DELETE_FILE,
    ActionType.RUN_COMMAND,
}

# Writing a new file is routine; overwriting an existing one needs approval.
_WRITE_ACTIONS = {ActionType.WRITE_FILE, ActionType.CREATE_DOCUMENT, ActionType.CREATE_SPREADSHEET}

# Button labels that submit or publish something externally.
_EXTERNAL_LABEL_RE = re.compile(
    r"(?i)\b(?:send|post|publish|tweet|submit|share|reply|comment|confirm|checkout|pay|buy|order|delete|remove|"
    r"invite|upload|apply)\b"
)
_CLICK_TYPES = {ActionType.UI_CLICK, ActionType.BROWSER_CLICK}


def _user_path(path_value: str) -> Path:
    text = os.path.expandvars(os.path.expanduser(str(path_value or "").strip()))
    lowered = text.replace("\\", "/").lower()
    home = Path.home()
    for prefix in ("desktop/",):
        if lowered.startswith(prefix):
            return home / "Desktop" / text[len(prefix):]
    if lowered in {"desktop", "~/desktop"}:
        return home / "Desktop"
    p = Path(text)
    if not p.is_absolute():
        p = home / p
    return p


class ActionClassifier:
    def classify(self, action: Action, confirm_yellow: bool = True) -> PolicyDecision:
        t = action.type

        if t == ActionType.RUN_PLAYBOOK:
            return PolicyDecision(
                allowed=True,
                risk=RiskLevel.YELLOW,
                requires_approval=True,
                reason="A saved playbook replays recorded mouse clicks and keys on your desktop.",
            )

        if t in RED_ACTIONS:
            return PolicyDecision(
                allowed=True,
                risk=RiskLevel.RED,
                requires_approval=True,
                reason=self._red_reason(action),
            )

        if t == ActionType.WRITE_CODE_FILE:
            return PolicyDecision(
                allowed=True,
                risk=RiskLevel.YELLOW,
                requires_approval=confirm_yellow,
                reason="This writes a code file. The approval shows the diff (before and after).",
            )

        if t in _WRITE_ACTIONS:
            raw_path = str(action.params.get("path", ""))
            if raw_path and _user_path(raw_path).exists():
                return PolicyDecision(
                    allowed=True,
                    risk=RiskLevel.YELLOW,
                    requires_approval=confirm_yellow,
                    reason="This action replaces an existing file.",
                )
            return PolicyDecision(allowed=True, risk=RiskLevel.GREEN, requires_approval=False, reason="Creates a new file.")

        if t in _CLICK_TYPES:
            label = " ".join(
                str(action.params.get(k, "")) for k in ("name", "text", "selector")
            ).strip() or action.target
            if label and _EXTERNAL_LABEL_RE.search(label):
                return PolicyDecision(
                    allowed=True,
                    risk=RiskLevel.RED,
                    requires_approval=True,
                    reason=f"Clicking '{label[:60]}' can send, submit or publish something externally.",
                )
            return PolicyDecision(allowed=True, risk=RiskLevel.GREEN, requires_approval=False)

        if t in YELLOW_ACTIONS:
            reason = {
                ActionType.CLOSE_APP: "Closing an application can lose unsaved work.",
                ActionType.MOVE_FILE: "This moves an existing file.",
                ActionType.RENAME_FILE: "This renames an existing file.",
            }[t]
            return PolicyDecision(
                allowed=True,
                risk=RiskLevel.YELLOW,
                requires_approval=confirm_yellow,
                reason=reason,
            )

        if t in GREEN_ACTIONS:
            return PolicyDecision(allowed=True, risk=RiskLevel.GREEN, requires_approval=False)

        # Any future action type defaults to the strictest non-blocked tier.
        return PolicyDecision(
            allowed=True,
            risk=RiskLevel.RED,
            requires_approval=True,
            reason="This action type is not marked routine.",
        )

    @staticmethod
    def _red_reason(action: Action) -> str:
        if action.type == ActionType.WHATSAPP_SEND:
            return "Sends a WhatsApp message to another person."
        if action.type == ActionType.EMAIL_SEND:
            return "Sends an email to another person."
        if action.type == ActionType.DELETE_FILE:
            return "Deletes data from disk."
        if action.type == ActionType.RUN_COMMAND:
            return "Runs a shell command on your computer."
        return "Externally visible or consequential action."
