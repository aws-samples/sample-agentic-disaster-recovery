"""Pydantic models for DR execution state and task tracking.

Aligned with the coordinator agent's three-table DynamoDB schema:
- dr_executions: one row per DR execution
- dr_tasks: one row per MRDR task (execution_id PK, task_key SK)
- dr_approvals: one row per approval request (approval_id PK)
"""

from datetime import datetime, timezone
from typing import Literal, Optional

from pydantic import BaseModel, Field


# -- Status literals (aligned with coordinator state.py) --

ExecutionStatus = Literal[
    "pending",
    "running",
    "awaiting_approval",
    "done",
    "failed",
    "aborted",
]

TaskStatus = Literal[
    "not_started",
    "running",
    "running_external",
    "done",
    "failed",
    "skipped",
    "awaiting_approval",
]

Stage = Literal["Pre-requisite", "MRDR", "MRDR-Failback"]

Scenario = Literal["migration", "initial_test", "annual_test", "dr_event"]

ApprovalStatus = Literal["PENDING", "APPROVED", "REJECTED"]

ApprovalActionType = Literal[
    "destructive_action",
    "tf_merge",
    "go_no_go",
    "policy_violation",
    "error_escalation",
]

# Legacy workflow type kept for backward-compat display
WorkflowType = Literal["failover", "failback"]

AgentType = Literal["readiness", "code", "infra", "validation", "coordination"]


# -- Task model (row in dr_tasks) --

class TaskRow(BaseModel):
    """Represents a single task row from the dr_tasks DynamoDB table."""

    execution_id: str
    task_key: str  # "{stage}#{sno:04d}"
    stage: str
    sno: int
    work_item_raw: str
    work_item_resolved: Optional[str] = None
    team_responsible_raw: Optional[str] = None
    team_responsible_resolved: Optional[str] = None
    task_class: Optional[str] = None
    routed_to: Optional[str] = None
    scenario_flags: dict = Field(default_factory=dict)
    sub_app: Optional[str] = None
    planned_start: Optional[str] = None
    planned_end: Optional[str] = None
    status: TaskStatus = "not_started"
    started_at: Optional[str] = None
    ended_at: Optional[str] = None
    duration_seconds: Optional[float] = None
    result: Optional[dict] = None
    error: Optional[dict] = None
    comments: list[dict] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    approval_id: Optional[str] = None

    @property
    def display_name(self) -> str:
        """Human-readable task name for UI display."""
        return self.work_item_resolved or self.work_item_raw

    @property
    def agent(self) -> str:
        """Agent badge label derived from routed_to."""
        if self.routed_to:
            return self.routed_to.replace("_agent", "").replace("_hook", "")
        return "coordination"

    def elapsed_time(self) -> Optional[float]:
        """Calculate elapsed time in seconds for this task."""
        if self.started_at is None:
            return None
        from datetime import datetime, timezone

        start = datetime.fromisoformat(self.started_at.replace("Z", "+00:00"))
        if self.ended_at:
            end = datetime.fromisoformat(self.ended_at.replace("Z", "+00:00"))
        elif self.status in ("running", "running_external", "awaiting_approval"):
            end = datetime.now(timezone.utc)
        else:
            return self.duration_seconds
        return max(0.0, (end - start).total_seconds())


# -- Execution model (row in dr_executions) --

class Execution(BaseModel):
    """Represents a DR execution row from the dr_executions DynamoDB table."""

    execution_id: str
    app_id: str
    scenario: str  # Scenario literal in practice
    status: ExecutionStatus = "pending"
    current_stage: Optional[str] = None
    current_sno: Optional[int] = None
    mrdr_plan_s3_uri: Optional[str] = None
    populated_log_s3_uri: Optional[str] = None
    runtime_session_id: Optional[str] = None
    app_registry_snapshot: dict = Field(default_factory=dict)
    feature_flags: dict = Field(default_factory=dict)
    started_at: Optional[str] = None
    ended_at: Optional[str] = None
    parent_execution_id: Optional[str] = None

    # Convenience properties for template compatibility
    @property
    def workflow_id(self) -> str:
        """Alias for templates that reference workflow_id."""
        return self.execution_id

    @property
    def workflow_type(self) -> str:
        """Map scenario to a display-friendly workflow type."""
        scenario_display = {
            "dr_event": "Failover",
            "annual_test": "Annual Test",
            "initial_test": "Initial Test",
            "migration": "Migration",
        }
        return scenario_display.get(self.scenario, self.scenario.replace("_", " ").title())

    @property
    def triggered_by(self) -> str:
        """Extract triggered_by from the registry snapshot or default."""
        return self.app_registry_snapshot.get("triggered_by", "system")

    @property
    def target_region(self) -> str:
        """Extract target region from registry snapshot."""
        return self.app_registry_snapshot.get("dr_region", "unknown")

    @property
    def created_at(self) -> Optional[datetime]:
        """Parse started_at as datetime for template rendering."""
        if self.started_at:
            return datetime.fromisoformat(self.started_at.replace("Z", "+00:00"))
        return None

    @property
    def updated_at(self) -> Optional[datetime]:
        """Parse ended_at or use now for elapsed calculation."""
        if self.ended_at:
            return datetime.fromisoformat(self.ended_at.replace("Z", "+00:00"))
        return datetime.now(timezone.utc)

    def elapsed_time(self) -> float:
        """Calculate total elapsed time in seconds."""
        if self.created_at is None:
            return 0.0
        if self.status in ("done", "failed", "aborted") and self.ended_at:
            end = datetime.fromisoformat(self.ended_at.replace("Z", "+00:00"))
        else:
            end = datetime.now(timezone.utc)
        return max(0.0, (end - self.created_at).total_seconds())


# -- Composite view model for the workflow detail page --

class WorkflowView(BaseModel):
    """Composite view combining execution + tasks for template rendering.

    This replaces the old monolithic WorkflowState model. Templates
    reference this object as 'workflow'.
    """

    execution: Execution
    tasks: list[TaskRow] = Field(default_factory=list)

    # Delegate common properties to execution
    @property
    def workflow_id(self) -> str:
        return self.execution.execution_id

    @property
    def app_id(self) -> str:
        return self.execution.app_id

    @property
    def workflow_type(self) -> str:
        return self.execution.workflow_type

    @property
    def status(self) -> str:
        return self.execution.status

    @property
    def triggered_by(self) -> str:
        return self.execution.triggered_by

    @property
    def target_region(self) -> str:
        return self.execution.target_region

    @property
    def created_at(self) -> Optional[datetime]:
        return self.execution.created_at

    @property
    def scenario(self) -> str:
        return self.execution.scenario

    @property
    def steps(self) -> list[TaskRow]:
        """Alias tasks as steps for template backward-compat."""
        return self.tasks

    def active_step(self) -> Optional[TaskRow]:
        """Return the currently active task."""
        for task in self.tasks:
            if task.status in ("running", "running_external", "awaiting_approval"):
                return task
        return None

    def has_pending_approval(self) -> bool:
        """Check if any task is awaiting approval or execution status indicates it."""
        if any(t.status == "awaiting_approval" for t in self.tasks):
            return True
        return self.execution.status == "awaiting_approval"

    def elapsed_time(self) -> float:
        """Total elapsed time in seconds."""
        return self.execution.elapsed_time()

    @property
    def readiness_report(self) -> Optional[dict]:
        """Check if readiness tasks completed with results."""
        for task in self.tasks:
            if task.routed_to == "readiness_agent" and task.status == "done" and task.result:
                return task.result
        return None

    @property
    def validation_report(self) -> Optional[dict]:
        """Check if validation tasks completed with results."""
        for task in self.tasks:
            if task.routed_to == "validation_agent" and task.status == "done" and task.result:
                return task.result
        return None


# -- Summary model for history list --

class ExecutionSummary(BaseModel):
    """Lightweight summary for the history list view."""

    execution_id: str
    app_id: str
    scenario: str
    status: ExecutionStatus
    started_at: Optional[str] = None
    ended_at: Optional[str] = None
    parent_execution_id: Optional[str] = None

    @property
    def workflow_id(self) -> str:
        return self.execution_id

    @property
    def workflow_type(self) -> str:
        scenario_display = {
            "dr_event": "Failover",
            "annual_test": "Annual Test",
            "initial_test": "Initial Test",
            "migration": "Migration",
        }
        return scenario_display.get(self.scenario, self.scenario.replace("_", " ").title())

    @property
    def triggered_by(self) -> str:
        return "system"  # Not stored at summary level

    @property
    def created_at(self) -> Optional[datetime]:
        if self.started_at:
            return datetime.fromisoformat(self.started_at.replace("Z", "+00:00"))
        return None

    @property
    def completed_at(self) -> Optional[datetime]:
        if self.ended_at:
            return datetime.fromisoformat(self.ended_at.replace("Z", "+00:00"))
        return None
