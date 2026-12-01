# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""DynamoDB state store for the coordinator.

Wraps three tables:

- ``dr_executions`` — one row per DR execution.
- ``dr_tasks`` — one row per MRDR task (``execution_id`` PK, ``task_key`` SK).
- ``dr_approvals`` — one row per approval request (``approval_id`` PK, GSI on
  ``executionId-status``).

All writes use conditional expressions to guarantee idempotency on chunk replay
(design N03). Timestamps are UTC ISO-8601 strings throughout.

The module intentionally exposes typed pydantic models at its public surface but
persists to DDB as native attributes — no JSON blob fields except where the
schema explicitly calls for them (e.g. ``resource_details`` on approvals).
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


# -- Type literals ---------------------------------------------------------------------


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


ApprovalStatus = Literal["PENDING", "APPROVED", "REJECTED"]

ApprovalActionType = Literal[
    "destructive_action",
    "tf_merge",
    "go_no_go",
    "policy_violation",
    "error_escalation",
]


# -- Timestamp helper -------------------------------------------------------------------


def utcnow_iso() -> str:
    """Return the current UTC timestamp as ISO-8601 with ``Z`` suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _ddb_safe(value: Any) -> Any:
    """Convert Python floats to ``Decimal`` recursively for DDB compatibility.

    boto3's DDB serializer rejects native ``float`` — we accept floats at the
    pydantic boundary for ergonomic caller code and convert at write time.
    """
    if isinstance(value, float):
        # str() round-trip avoids the floating-point binary-representation surprise
        # that Decimal(float) would produce (e.g. Decimal(0.1) -> long tail).
        return Decimal(str(value))
    if isinstance(value, dict):
        return {k: _ddb_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_ddb_safe(v) for v in value]
    if isinstance(value, tuple):
        return tuple(_ddb_safe(v) for v in value)
    return value


# -- Pydantic models --------------------------------------------------------------------


class Execution(BaseModel):
    """Row in ``dr_executions``."""

    model_config = ConfigDict(extra="allow")  # forward-compat: store may stash extras

    execution_id: str = Field(..., min_length=1)
    app_id: str
    scenario: str
    status: ExecutionStatus = "pending"
    current_stage: Stage | None = None
    current_sno: int | None = None
    mrdr_plan_s3_uri: str | None = None
    populated_log_s3_uri: str | None = None
    runtime_session_id: str | None = None
    app_registry_snapshot: dict[str, Any] = Field(default_factory=dict)
    feature_flags: dict[str, Any] = Field(default_factory=dict)
    started_at: str | None = None
    ended_at: str | None = None
    parent_execution_id: str | None = None


class TaskRow(BaseModel):
    """Row in ``dr_tasks``."""

    model_config = ConfigDict(extra="allow")

    execution_id: str
    task_key: str  # "{stage}#{sno:04d}"
    stage: Stage
    sno: int
    work_item_raw: str
    work_item_resolved: str | None = None
    team_responsible_raw: str | None = None
    team_responsible_resolved: str | None = None
    task_class: str | None = Field(default=None, alias="class")
    routed_to: str | None = None
    scenario_flags: dict[str, bool] = Field(default_factory=dict)
    sub_app: str | None = None
    planned_start: str | None = None
    planned_end: str | None = None
    status: TaskStatus = "not_started"
    started_at: str | None = None
    ended_at: str | None = None
    duration_seconds: float | None = None
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    comments: list[dict[str, str]] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    approval_id: str | None = None

    @staticmethod
    def build_task_key(stage: str, sno: int) -> str:
        """Canonical ``{stage}#{sno:04d}`` key-builder."""
        return f"{stage}#{sno:04d}"


class ApprovalRequest(BaseModel):
    """Input used with :meth:`StateStore.create_approval`.

    All caller-populated fields. The store adds ``approval_id``, ``status`` and
    ``requested_at``.
    """

    model_config = ConfigDict(extra="forbid")

    execution_id: str
    task_key: str | None = None
    action_type: ApprovalActionType
    action_description: str
    resource_details: str | None = None  # JSON string (design §5.1.3)
    approvers: list[str] = Field(default_factory=list)
    requested_by: str | None = None


class Approval(BaseModel):
    """A row in ``dr_approvals``."""

    model_config = ConfigDict(extra="allow")

    approval_id: str
    execution_id: str | None = None
    workflow_id: str | None = None  # transition-window synonym for execution_id
    task_key: str | None = None
    action_type: str
    action_description: str
    resource_details: str | None = None
    approvers: list[str] = Field(default_factory=list)
    status: ApprovalStatus = "PENDING"
    requested_at: str
    requested_by: str | None = None
    decided_at: str | None = None
    decided_by: str | None = None
    decision_reason: str | None = None


# -- Config -----------------------------------------------------------------------------


@dataclass(frozen=True)
class StateTables:
    """The three DDB table names the store writes to."""

    executions: str
    tasks: str
    approvals: str

    @classmethod
    def from_env(cls) -> "StateTables":
        """Build from the canonical environment-variable trio."""
        return cls(
            executions=os.environ["DDB_EXECUTIONS_TABLE"],
            tasks=os.environ["DDB_TASKS_TABLE"],
            approvals=os.environ["DDB_APPROVALS_TABLE"],
        )


APPROVALS_GSI_NAME = "executionId-status-index"
"""Name of the GSI on ``dr_approvals`` for ``execution_id`` + ``status`` lookups."""


# -- StateStore --------------------------------------------------------------------------


class StateStore:
    """Typed, idempotent wrapper around the three DDB tables.

    The implementation uses ``boto3.resource("dynamodb")`` internally because the
    resource-level API gives cleaner type-marshalling for nested attributes (maps,
    lists) than the low-level client, and the ``batch_writer`` helper handles
    pagination for us.
    """

    def __init__(
        self,
        region: str,
        tables: StateTables,
        ddb_resource: Any = None,
    ) -> None:
        """Construct the store.

        Args:
            region: AWS region for the DDB client.
            tables: The three table names.
            ddb_resource: Optional injected resource (tests use moto-backed
                ``boto3.resource("dynamodb", region_name=...)`` here).
        """
        import boto3  # noqa: PLC0415

        self._region = region
        self._tables = tables
        self._ddb = (
            ddb_resource
            if ddb_resource is not None
            else boto3.resource("dynamodb", region_name=region)
        )
        self._executions_table = self._ddb.Table(tables.executions)
        self._tasks_table = self._ddb.Table(tables.tasks)
        self._approvals_table = self._ddb.Table(tables.approvals)

    # -- Executions --------------------------------------------------------------------

    def create_execution(self, execution: Execution) -> None:
        """Insert a new execution row. Raises ``ConditionalCheckFailedException``
        if the ``execution_id`` already exists (idempotency guard)."""
        item = execution.model_dump(by_alias=True, exclude_none=True)
        if item.get("started_at") is None:
            item["started_at"] = utcnow_iso()
        self._executions_table.put_item(
            Item=_ddb_safe(item),
            ConditionExpression="attribute_not_exists(execution_id)",
        )

    def get_execution(self, execution_id: str) -> Execution | None:
        """Fetch a single execution; ``None`` if it doesn't exist."""
        response = self._executions_table.get_item(Key={"execution_id": execution_id})
        item = response.get("Item")
        if not item:
            return None
        return Execution.model_validate(item)

    def update_execution_status(
        self,
        execution_id: str,
        status: ExecutionStatus,
        **extra: Any,
    ) -> None:
        """Update ``status`` (and optional extra fields) on an existing execution.

        Raises ``ConditionalCheckFailedException`` if the row doesn't exist.
        """
        update_parts = ["#s = :status"]
        expr_names: dict[str, str] = {"#s": "status"}
        expr_values: dict[str, Any] = {":status": status}
        for i, (k, v) in enumerate(extra.items()):
            placeholder_name = f"#f{i}"
            placeholder_value = f":v{i}"
            update_parts.append(f"{placeholder_name} = {placeholder_value}")
            expr_names[placeholder_name] = k
            expr_values[placeholder_value] = _ddb_safe(v)

        self._executions_table.update_item(
            Key={"execution_id": execution_id},
            UpdateExpression="SET " + ", ".join(update_parts),
            ExpressionAttributeNames=expr_names,
            ExpressionAttributeValues=expr_values,
            ConditionExpression="attribute_exists(execution_id)",
        )

    # -- Tasks -------------------------------------------------------------------------

    def create_tasks_bulk(self, execution_id: str, tasks: list[TaskRow]) -> None:
        """Insert many task rows via ``batch_writer``.

        Overwrite semantics. Callers should seed once per execution at bootstrap;
        chunk-replay idempotency is enforced by :meth:`transition_task`, not by
        this method.
        """
        with self._tasks_table.batch_writer() as writer:
            for task in tasks:
                item = task.model_dump(by_alias=True, exclude_none=True)
                item["execution_id"] = execution_id  # ensure PK is set
                writer.put_item(Item=_ddb_safe(item))

    def get_task(self, execution_id: str, task_key: str) -> TaskRow | None:
        """Fetch a single task by its composite key."""
        response = self._tasks_table.get_item(
            Key={"execution_id": execution_id, "task_key": task_key},
        )
        item = response.get("Item")
        if not item:
            return None
        return TaskRow.model_validate(item)

    def get_pending_tasks(
        self,
        execution_id: str,
        stage: str | None = None,
    ) -> list[TaskRow]:
        """Return tasks with ``status = not_started``, sno-ordered.

        If ``stage`` is given, filters to that stage. Results are naturally
        sorted by ``task_key`` (which is ``{stage}#{sno:04d}``) because DDB
        returns query results in sort-key order.
        """
        query_kwargs: dict[str, Any] = {
            "KeyConditionExpression": "execution_id = :eid",
            "ExpressionAttributeValues": {":eid": execution_id, ":status": "not_started"},
            "FilterExpression": "#s = :status",
            "ExpressionAttributeNames": {"#s": "status"},
        }
        if stage is not None:
            query_kwargs["KeyConditionExpression"] += " AND begins_with(task_key, :stage_prefix)"
            query_kwargs["ExpressionAttributeValues"][":stage_prefix"] = f"{stage}#"

        response = self._tasks_table.query(**query_kwargs)
        items = response.get("Items", [])
        return [TaskRow.model_validate(i) for i in items]

    def transition_task(
        self,
        execution_id: str,
        task_key: str,
        from_status: TaskStatus,
        to_status: TaskStatus,
        **fields: Any,
    ) -> bool:
        """Atomically transition a task. Returns ``True`` on success, ``False``
        if the row is not in ``from_status`` (ConditionalCheckFailed).

        Auto-maintained timestamp semantics:
        - ``to_status in {"running", "running_external"}`` and no ``started_at``
          in ``fields`` → sets ``started_at = utcnow_iso()``.
        - ``to_status in {"done", "failed", "skipped"}`` and no ``ended_at``
          in ``fields`` → sets ``ended_at = utcnow_iso()``.
        """
        from botocore.exceptions import ClientError  # noqa: PLC0415

        # Auto-populate timestamps when relevant.
        auto_fields: dict[str, Any] = {}
        if to_status in ("running", "running_external") and "started_at" not in fields:
            auto_fields["started_at"] = utcnow_iso()
        if to_status in ("done", "failed", "skipped") and "ended_at" not in fields:
            auto_fields["ended_at"] = utcnow_iso()
        merged = {**auto_fields, **fields}

        update_parts = ["#s = :to_status"]
        expr_names: dict[str, str] = {"#s": "status"}
        expr_values: dict[str, Any] = {":to_status": to_status, ":from_status": from_status}
        for i, (k, v) in enumerate(merged.items()):
            placeholder_name = f"#f{i}"
            placeholder_value = f":v{i}"
            update_parts.append(f"{placeholder_name} = {placeholder_value}")
            expr_names[placeholder_name] = k
            expr_values[placeholder_value] = _ddb_safe(v)

        try:
            self._tasks_table.update_item(
                Key={"execution_id": execution_id, "task_key": task_key},
                UpdateExpression="SET " + ", ".join(update_parts),
                ExpressionAttributeNames=expr_names,
                ExpressionAttributeValues=expr_values,
                ConditionExpression="#s = :from_status",
            )
            return True
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code == "ConditionalCheckFailedException":
                return False
            raise

    def append_task_comment(
        self,
        execution_id: str,
        task_key: str,
        author: str,
        text: str,
        timestamp: str | None = None,
    ) -> None:
        """Append a ``{ts, author, text}`` comment to the task's ``comments`` list.

        Handles the first-comment-empty-list case by using ``if_not_exists``.
        """
        ts = timestamp if timestamp is not None else utcnow_iso()
        new_comment = {"ts": ts, "author": author, "text": text}

        self._tasks_table.update_item(
            Key={"execution_id": execution_id, "task_key": task_key},
            UpdateExpression=(
                "SET comments = list_append(if_not_exists(comments, :empty), :new)"
            ),
            ExpressionAttributeValues={
                ":empty": [],
                ":new": [new_comment],
            },
        )

    # -- Approvals ---------------------------------------------------------------------

    def create_approval(self, request: ApprovalRequest) -> str:
        """Create a ``PENDING`` approval row. Returns the generated approval_id."""
        approval_id = str(uuid.uuid4())
        now = utcnow_iso()
        item: dict[str, Any] = {
            "approval_id": approval_id,
            "execution_id": request.execution_id,
            "workflow_id": request.execution_id,  # write both during transition window
            "action_type": request.action_type,
            "action_description": request.action_description,
            "status": "PENDING",
            "requested_at": now,
        }
        if request.task_key is not None:
            item["task_key"] = request.task_key
        if request.resource_details is not None:
            item["resource_details"] = request.resource_details
        if request.approvers:
            item["approvers"] = request.approvers
        if request.requested_by is not None:
            item["requested_by"] = request.requested_by

        self._approvals_table.put_item(
            Item=_ddb_safe(item),
            ConditionExpression="attribute_not_exists(approval_id)",
        )
        return approval_id

    def adopt_approval(
        self,
        approval_id: str,
        execution_id: str,
        task_key: str | None,
        approvers: list[str],
        requested_by: str = "coordinator",
    ) -> bool:
        """Attach Path B fields to an approval row that originated in Path A.

        When Path A (blocking-poll MCP Lambda) times out at 600 s, the
        sub-agent returns ``needs_approval`` with the existing DDB
        ``approval_id``. The coordinator then adopts that row — rather than
        creating a new one — by backfilling the Path B fields the chunk loop
        needs to drive return-and-resume (§6.3.3).

        Conditional on the row still being ``PENDING``; returns ``False`` if
        the row was already decided (rare race: decision arrived after the
        timeout but before adoption).
        """
        from botocore.exceptions import ClientError  # noqa: PLC0415

        try:
            self._approvals_table.update_item(
                Key={"approval_id": approval_id},
                UpdateExpression=(
                    "SET execution_id = :eid, workflow_id = :eid, "
                    "approvers = :approvers, requested_by = :rb"
                    + (", task_key = :tk" if task_key is not None else "")
                ),
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues=_ddb_safe(
                    {
                        ":eid": execution_id,
                        ":approvers": approvers,
                        ":rb": requested_by,
                        ":pending": "PENDING",
                        **({":tk": task_key} if task_key is not None else {}),
                    },
                ),
                ConditionExpression="#s = :pending",
            )
            return True
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code == "ConditionalCheckFailedException":
                return False
            raise

    def get_approval(self, approval_id: str) -> Approval | None:
        """Fetch a single approval; ``None`` if not found."""
        response = self._approvals_table.get_item(Key={"approval_id": approval_id})
        item = response.get("Item")
        if not item:
            return None
        return Approval.model_validate(item)

    def list_pending_approvals(self, execution_id: str) -> list[Approval]:
        """Query the GSI for ``PENDING`` approvals tied to ``execution_id``."""
        response = self._approvals_table.query(
            IndexName=APPROVALS_GSI_NAME,
            KeyConditionExpression="execution_id = :eid AND #s = :status",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":eid": execution_id, ":status": "PENDING"},
        )
        items = response.get("Items", [])
        return [Approval.model_validate(i) for i in items]

    def record_approval_decision(
        self,
        approval_id: str,
        decision: Literal["APPROVED", "REJECTED"],
        decided_by: str,
        reason: str,
    ) -> bool:
        """Record a decision on a ``PENDING`` approval.

        Returns ``True`` on success. Returns ``False`` if:
        - the approval doesn't exist, OR
        - the approval is already decided (not in ``PENDING``).
        """
        from botocore.exceptions import ClientError  # noqa: PLC0415

        try:
            self._approvals_table.update_item(
                Key={"approval_id": approval_id},
                UpdateExpression=(
                    "SET #s = :decision, decided_at = :now, decided_by = :by, "
                    "decision_reason = :reason"
                ),
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":decision": decision,
                    ":now": utcnow_iso(),
                    ":by": decided_by,
                    ":reason": reason,
                    ":pending": "PENDING",
                },
                ConditionExpression=(
                    "attribute_exists(approval_id) AND #s = :pending"
                ),
            )
            return True
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code == "ConditionalCheckFailedException":
                return False
            raise


__all__ = [
    "APPROVALS_GSI_NAME",
    "Approval",
    "ApprovalActionType",
    "ApprovalRequest",
    "ApprovalStatus",
    "Execution",
    "ExecutionStatus",
    "Stage",
    "StateStore",
    "StateTables",
    "TaskRow",
    "TaskStatus",
    "utcnow_iso",
]
