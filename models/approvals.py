"""Approval and risk models."""
from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class RiskLevel(str, Enum):
    GREEN = "green"
    YELLOW = "yellow"
    RED = "red"
    BLOCKED = "blocked"


class ApprovalStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    DENIED = "denied"
    EXPIRED = "expired"
    CONSUMED = "consumed"
    INVALIDATED = "invalidated"


class ApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    task_id: int | None = None
    risk: RiskLevel
    title: str
    action: dict[str, Any] = Field(default_factory=dict)
    recipient: str = ""
    destination: str = ""
    content: str = ""
    consequences: str = ""
    signature: str
    created_at: float
    expires_at: float
    status: ApprovalStatus = ApprovalStatus.PENDING


class PolicyDecision(BaseModel):
    allowed: bool
    risk: RiskLevel
    requires_approval: bool = False
    reason: str = ""
    blocked: bool = False
