"""Decide how to recover from a failed action.

Rules: never blindly repeat a failed action, allow one retry of a transient
failure, ask the user when the problem is ambiguous, abort after repeated
failures.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from models.actions import Action


class RecoveryAction(str, Enum):
    RETRY = "retry"
    REPLAN = "replan"
    ASK_USER = "ask_user"
    ABORT = "abort"


@dataclass
class RecoveryDecision:
    action: RecoveryAction
    reason: str
    hint: str = ""


class RecoveryManager:
    def __init__(self, max_consecutive_failures: int = 3, max_same_action: int = 2) -> None:
        self.max_consecutive_failures = max(1, int(max_consecutive_failures))
        self.max_same_action = max(1, int(max_same_action))

    def decide(
        self,
        action: Action,
        error: str,
        signature_counts: dict[str, int],
        consecutive_failures: int,
    ) -> RecoveryDecision:
        error_l = (error or "").lower()
        repeats = signature_counts.get(action.signature(), 0)

        if consecutive_failures >= self.max_consecutive_failures:
            return RecoveryDecision(
                RecoveryAction.ABORT,
                f"{consecutive_failures} actions failed in a row.",
                "Stop and report the failure honestly to the user.",
            )
        if "emergency stop" in error_l:
            return RecoveryDecision(RecoveryAction.ABORT, "Emergency stop is active.", "")
        if "administrator" in error_l or "elevated" in error_l or "protected windows" in error_l:
            return RecoveryDecision(
                RecoveryAction.ASK_USER,
                "The window needs permissions Auren must not bypass.",
                "Tell the user this window is protected or elevated and ask how they want to continue without bypassing security.",
            )
        if "focus changed" in error_l:
            return RecoveryDecision(
                RecoveryAction.RETRY,
                "Window focus changed before the input was sent.",
                "Re-observe the windows, focus the right window again, then retry.",
            )
        if "multiple" in error_l or "ambiguous" in error_l:
            return RecoveryDecision(
                RecoveryAction.ASK_USER,
                "The target is ambiguous.",
                "Ask the user to choose the exact target (contact, file or window).",
            )
        if repeats >= self.max_same_action:
            return RecoveryDecision(
                RecoveryAction.REPLAN,
                "The same action already failed more than once. Do not repeat it.",
                "Use a different approach (another control, another action type) or ask the user.",
            )
        if repeats == 1:
            return RecoveryDecision(
                RecoveryAction.RETRY,
                "First failure of this action. One retry is allowed with a fresh observation.",
                "The previous attempt failed once. Check the latest observation before retrying.",
            )
        if "not found" in error_l or "no open window" in error_l or "no matching" in error_l:
            return RecoveryDecision(
                RecoveryAction.REPLAN,
                "The target was not found.",
                "Search again or choose a different target. Do not repeat the same lookup unchanged.",
            )
        return RecoveryDecision(
            RecoveryAction.REPLAN,
            "The action failed; adapt the approach.",
            "Analyse the error and choose a different action.",
        )
