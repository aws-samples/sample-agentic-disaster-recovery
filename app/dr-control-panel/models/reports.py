"""Pydantic models for readiness reports, validation reports, agent traces, and error responses.

This module provides the data models used by the reports and traces routers
to parse structured data from DynamoDB workflow state and the AgentCore
Observability API.
"""

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel


# --- Readiness Report Models ---

CheckStatus = Literal["PASS", "FAIL", "WARN"]
ReportStatus = Literal["PASS", "FAIL"]
ValidationCategory = Literal[
    "resource_verification",
    "health_check",
    "database_integrity",
    "dns_propagation",
]
TraceStatus = Literal["success", "error"]


class ReadinessCheck(BaseModel):
    """A single check within a readiness report.

    Each check evaluates one aspect of DR readiness for a specific AWS service
    (e.g., RDS replication lag, Route53 health check status).

    Fields:
        name: Human-readable check name (e.g., "RDS Replication Lag").
        service: AWS service being checked (e.g., "RDS", "Route53", "EC2").
        status: Result of the check — PASS, FAIL, or WARN.
        detail: Explanation of the check result.
        remediation: Suggested fix when status is FAIL or WARN. None for PASS.
    """

    name: str
    service: str
    status: CheckStatus
    detail: str
    remediation: Optional[str] = None


class ReadinessReport(BaseModel):
    """Aggregated readiness report produced by the Readiness Agent.

    Contains the overall pass/fail status and individual checks that were
    evaluated before a DR workflow can proceed.

    Fields:
        app_id: Application identifier this report belongs to.
        status: Overall report status — PASS only if all checks pass.
        timestamp: When the report was generated.
        primary_region: The primary AWS region evaluated.
        dr_region: The DR target region evaluated.
        checks: List of individual readiness checks performed.
        summary: Human-readable summary of the report findings.
    """

    app_id: str
    status: ReportStatus
    timestamp: datetime
    primary_region: str
    dr_region: str
    checks: list[ReadinessCheck]
    summary: str


# --- Validation Report Models ---


class ValidationCheck(BaseModel):
    """A single check within a post-deployment validation report.

    Each check verifies one aspect of the DR environment after failover/failback
    has been applied (e.g., health check passing, DNS propagation complete).

    Fields:
        name: Human-readable check name (e.g., "ALB Health Check").
        category: Classification of the check type.
        status: Result of the check — PASS or FAIL.
        detail: Explanation of the check result.
    """

    name: str
    category: ValidationCategory
    status: ReportStatus
    detail: str


class ValidationReport(BaseModel):
    """Aggregated validation report produced by the Validation Agent.

    Contains the overall pass/fail status and individual checks that verify
    the DR environment is functioning correctly after deployment.

    Fields:
        app_id: Application identifier this report belongs to.
        status: Overall report status — PASS only if all checks pass.
        timestamp: When the report was generated.
        checks: List of individual validation checks performed.
        summary: Human-readable summary of the validation findings.
    """

    app_id: str
    status: ReportStatus
    timestamp: datetime
    checks: list[ValidationCheck]
    summary: str


# --- Agent Trace Models ---


class TraceEntry(BaseModel):
    """A single agent tool invocation trace entry.

    Represents one tool call made by an agent during workflow execution,
    captured via AgentCore Observability.

    Fields:
        trace_id: Unique identifier for this trace entry.
        agent: Name of the agent that made the call (e.g., "readiness", "infra").
        tool_name: Name of the tool invoked (e.g., "call_aws_api", "call_tf_cloud_api").
        input_params: Parameters passed to the tool.
        output_result: Tool execution result, None if still in progress or on error.
        duration_ms: Execution duration in milliseconds.
        timestamp: When the tool invocation started.
        status: Whether the invocation succeeded or errored.
    """

    trace_id: str
    agent: str
    tool_name: str
    input_params: dict
    output_result: Optional[dict] = None
    duration_ms: int
    timestamp: datetime
    status: TraceStatus


class TraceGroup(BaseModel):
    """A group of trace entries belonging to a single agent.

    Entries within a group are ordered chronologically (ascending by timestamp).

    Fields:
        agent: Name of the agent this group belongs to.
        entries: Chronologically ordered list of trace entries for this agent.
    """

    agent: str
    entries: list[TraceEntry]


# --- Error Response Model ---


class ErrorResponse(BaseModel):
    """Structured error response returned to the UI for user-friendly error display.

    Used by FastAPI exception handlers to provide consistent, safe error
    information without exposing internal implementation details or stack traces.

    Fields:
        error_code: Machine-readable error code (e.g., "WORKFLOW_NOT_FOUND", "UNAUTHORIZED").
        message: User-friendly error message suitable for display.
        detail: Additional context about the error. Never contains raw stack traces.
        retry_after: Seconds the client should wait before retrying (for 503/429 responses).
        suggested_action: Guidance for the user on what to do next.
    """

    error_code: str
    message: str
    detail: Optional[str] = None
    retry_after: Optional[int] = None
    suggested_action: str
