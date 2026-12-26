"""Local policy engine — the single gate before any computer action runs."""
from __future__ import annotations

from typing import Any

from models.actions import Action
from models.approvals import PolicyDecision, RiskLevel
from safety.action_classifier import ActionClassifier
from safety.approval_manager import ApprovalManager
from safety.emergency_stop import EMERGENCY_STOP, EmergencyStop
from safety.payment_blocker import PAYMENT_BLOCK_MESSAGE, PAYMENT_BLOCKER, PaymentBlocker


class PolicyEngine:
    def __init__(
        self,
        classifier: ActionClassifier | None = None,
        approval_manager: ApprovalManager | None = None,
        payment_blocker: PaymentBlocker | None = None,
        emergency_stop: EmergencyStop | None = None,
        settings: Any = None,
    ) -> None:
        self.classifier = classifier or ActionClassifier()
        self.approvals = approval_manager or ApprovalManager()
        self.payment_blocker = payment_blocker or PAYMENT_BLOCKER
        self.emergency_stop = emergency_stop or EMERGENCY_STOP
        self.settings = settings

    def _confirm_yellow(self) -> bool:
        if self.settings is None:
            return True
        try:
            return bool(self.settings.get_bool("confirm_yellow", True))
        except Exception:
            return True

    def evaluate(self, action: Action, task_id: int | None = None, goal_text: str = "") -> PolicyDecision:
        # 1. Emergency stop always wins and never offers approval.
        if self.emergency_stop.is_stopped():
            return PolicyDecision(
                allowed=False,
                risk=RiskLevel.BLOCKED,
                requires_approval=False,
                blocked=True,
                reason="Emergency stop is active. Clear it to continue.",
            )

        # 2. Permanent payment blocker. Always checked, never approvable.
        if goal_text:
            intent = self.payment_blocker.check_intent(goal_text)
            if intent.blocked:
                return self._blocked_decision(intent.reason)
        payment = self.payment_blocker.check_action(action)
        if payment.blocked:
            return self._blocked_decision(f"{payment.reason} {payment.message}")

        # 3. Risk tier from the independent classifier.
        return self.classifier.classify(action, confirm_yellow=self._confirm_yellow())

    @staticmethod
    def payment_blocker_message() -> str:
        return PAYMENT_BLOCK_MESSAGE

    @staticmethod
    def _blocked_decision(reason: str) -> PolicyDecision:
        # Blocked actions must never present an approval path.
        return PolicyDecision(
            allowed=False,
            risk=RiskLevel.BLOCKED,
            requires_approval=False,
            blocked=True,
            reason=reason,
        )

    def can_run(self, action: Action, approval_id: str | None = None, task_id: int | None = None) -> tuple[bool, str]:
        """Final check right before execution, including approval validation."""
        if self.emergency_stop.is_stopped():
            return False, "Emergency stop is active."
        payment = self.payment_blocker.check_action(action)
        if payment.blocked:
            return False, f"{payment.reason} {payment.message}"
        if approval_id:
            action_obj = action
            ok, reason = self.approvals.consume(approval_id, action_obj, task_id)
            if not ok:
                return False, reason
        return True, "Allowed."
