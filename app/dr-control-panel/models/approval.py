"""Pydantic models for approval gates in DR workflows.

Aligned with the coordinator's dr_approvals DynamoDB table schema.
Each approval is a standalone row with approval_id PK and a GSI on
execution_id + status.
"""

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

from models.workflow import ApprovalActionType, ApprovalStatus

__all__ = ["Approval", "ApprovalActionType", "ApprovalStatus"]


class Approval(BaseModel):
    """Represents a row in the dr_approvals DynamoDB table.

    Used by the approvals router to render gate-specific context and
    collect decisions from authorized users.
    """

    approval_id: str
    execution_id: Optional[str] = None
    workflow_id: Optional[str] = None  # Transition-window synonym for execution_id
    task_key: Optional[str] = None
    action_type: str  # ApprovalActionType in practice
    action_description: str
    resource_details: Optional[str] = None  # JSON string with gate-specific context
    approvers: list[str] = Field(default_factory=list)
    status: ApprovalStatus = "PENDING"
    requested_at: Optional[str] = None
    requested_by: Optional[str] = None
    decided_at: Optional[str] = None
    decided_by: Optional[str] = None
    decision_reason: Optional[str] = None

    @property
    def gate_type(self) -> str:
        """Alias for template backward-compat (maps action_type to display name)."""
        return self.action_type

    @property
    def is_pending(self) -> bool:
        return self.status == "PENDING"
