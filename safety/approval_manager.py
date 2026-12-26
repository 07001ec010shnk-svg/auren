"""Approval records bound to one exact action.

An approval is valid only for the exact action signature it was requested for
(type, target, params, recipient and content), for the same task, before it
expires, and only once.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from typing import Any, Callable

from models.actions import Action
from models.approvals import ApprovalRequest, ApprovalStatus, RiskLevel


def bind_signature(task_id: int | None, action: Action | dict[str, Any]) -> str:
    """Stable hash covering task, action type, target and full params/content."""
    if isinstance(action, Action):
        payload = {"type": action.type.value, "target": action.target, "params": action.params}
    else:
        payload = dict(action)
        payload.pop("signature", None)
    canonical = json.dumps(
        {"task_id": task_id, **payload}, sort_keys=True, ensure_ascii=False, default=str
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ApprovalManager:
    def __init__(self, ttl_seconds: int = 180, clock: Callable[[], float] = time.time):
        self.ttl_seconds = ttl_seconds
        self._clock = clock
        self._lock = threading.RLock()
        self._requests: dict[str, ApprovalRequest] = {}

    # ---- lifecycle --------------------------------------------------------
    def create(
        self,
        *,
        task_id: int | None,
        action: Action,
        risk: RiskLevel,
        title: str,
        recipient: str = "",
        destination: str = "",
        content: str = "",
        consequences: str = "",
    ) -> ApprovalRequest:
        now = self._clock()
        signature = bind_signature(task_id, action)
        request = ApprovalRequest(
            id=uuid.uuid4().hex,
            task_id=task_id,
            risk=risk,
            title=title,
            action={"type": action.type.value, "target": action.target, "params": action.params},
            recipient=recipient,
            destination=destination,
            content=content,
            consequences=consequences,
            signature=signature,
            created_at=now,
            expires_at=now + self.ttl_seconds,
        )
        with self._lock:
            self._requests[request.id] = request
        return request

    def approve(self, approval_id: str, signature: str | None = None) -> bool:
        """Approve the exact request that was shown to the user."""
        with self._lock:
            req = self._requests.get(approval_id)
            if req is None or req.status != ApprovalStatus.PENDING:
                return False
            if self._clock() >= req.expires_at:
                req.status = ApprovalStatus.EXPIRED
                return False
            if signature is not None and signature != req.signature:
                req.status = ApprovalStatus.INVALIDATED
                return False
            req.status = ApprovalStatus.APPROVED
            return True

    def deny(self, approval_id: str) -> bool:
        with self._lock:
            req = self._requests.get(approval_id)
            if req is None or req.status != ApprovalStatus.PENDING:
                return False
            req.status = ApprovalStatus.DENIED
            return True

    def validate(self, approval_id: str, action: Action, task_id: int | None = None) -> tuple[bool, str]:
        """Check that an approval is still valid for this exact action."""
        with self._lock:
            req = self._requests.get(approval_id)
            if req is None:
                return False, "Approval request not found."
            if req.status == ApprovalStatus.APPROVED:
                pass
            elif req.status == ApprovalStatus.PENDING:
                return False, "The approval has not been granted."
            elif req.status == ApprovalStatus.EXPIRED or self._clock() >= req.expires_at:
                req.status = ApprovalStatus.EXPIRED
                return False, "The approval has expired."
            elif req.status == ApprovalStatus.CONSUMED:
                return False, "The approval was already used."
            else:
                return False, f"The approval is not valid (status: {req.status.value})."
            if self._clock() >= req.expires_at:
                req.status = ApprovalStatus.EXPIRED
                return False, "The approval has expired."
            if task_id is not None and req.task_id != task_id:
                req.status = ApprovalStatus.INVALIDATED
                return False, "The approval belongs to a different task."
            if bind_signature(req.task_id, action) != req.signature:
                req.status = ApprovalStatus.INVALIDATED
                return False, "The action changed after approval. The approval is no longer valid."
            return True, "Approved."

    def consume(self, approval_id: str, action: Action, task_id: int | None = None) -> tuple[bool, str]:
        """Validate and mark an approved action as used (single use)."""
        with self._lock:
            ok, reason = self.validate(approval_id, action, task_id)
            if not ok:
                return False, reason
            self._requests[approval_id].status = ApprovalStatus.CONSUMED
            return True, "Approved and consumed."

    def invalidate_all(self) -> None:
        """Invalidate every approval that was not used yet (pending or approved)."""
        with self._lock:
            for req in self._requests.values():
                if req.status in (ApprovalStatus.PENDING, ApprovalStatus.APPROVED):
                    req.status = ApprovalStatus.INVALIDATED

    def expire_stale(self) -> None:
        now = self._clock()
        with self._lock:
            for req in self._requests.values():
                if req.status == ApprovalStatus.PENDING and now >= req.expires_at:
                    req.status = ApprovalStatus.EXPIRED

    def get(self, approval_id: str) -> ApprovalRequest | None:
        with self._lock:
            return self._requests.get(approval_id)
