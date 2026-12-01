# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Local tools for the coordination agent."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from strands import tool

if TYPE_CHECKING:
    from app.coordination_agent.state import StateStore

logger = logging.getLogger(__name__)

_state_store: StateStore | None = None

_SCENARIO_TO_COLUMN = {
    "migration": "Migration",
    "initial_test": "Initial MRDR Test",
    "annual_test": "Annual DR Test",
    "dr_event": "DR Event",
}


def set_state_store(store: StateStore) -> None:
    """Set the module-level state store used by all tools."""
    global _state_store
    _state_store = store


def _store() -> StateStore:
    if _state_store is None:
        raise RuntimeError("StateStore not initialised — call set_state_store() first")
    return _state_store


@tool
def parse_mrdr_plan(s3_uri: str, scenario: str, app_registry_json: str) -> str:
    """Download an MRDR plan from S3, filter by scenario, resolve placeholders, and return a formatted task list.

    Args:
        s3_uri: S3 URI of the MRDR xlsx workbook.
        scenario: One of migration, initial_test, annual_test, dr_event.
        app_registry_json: JSON string of the AppRegistry object.
    """
    from app.coordination_agent.mrdr_parser import parse_mrdr_xlsx_bytes
    from app.coordination_agent.payload import AppRegistry
    from app.coordination_agent.s3_io import download_plan

    registry = AppRegistry.model_validate_json(app_registry_json)
    data = download_plan(s3_uri)
    plan = parse_mrdr_xlsx_bytes(data)

    column = _SCENARIO_TO_COLUMN.get(scenario)
    if not column:
        return f"ERROR: unknown scenario '{scenario}'"

    # Filter tasks by scenario flag
    filtered = [t for t in plan.tasks if t.scenario_flags.get(column)]

    # Resolve placeholders
    lines: list[str] = []
    for t in filtered:
        text = t.work_item_raw
        text = text.replace("<app name>", registry.app_id)
        text = text.replace("<business unit>", registry.business_unit)
        if registry.sub_app:
            text = text.replace("<sub-app>", registry.sub_app)
        task_key = f"{t.stage}#{t.sno:04d}"
        lines.append(f"[{task_key}] ({t.stage} #{t.sno}) {text}")

    return "\n".join(lines) if lines else "No tasks matched the scenario filter."


@tool
def request_approval(
    execution_id: str,
    task_key: str,
    action_summary: str,
    approvers: list[str],
    approval_type: str,
) -> dict:
    """Request human approval for a destructive or gated operation.

    Args:
        execution_id: Current DR execution ID.
        task_key: The task requiring approval.
        action_summary: Human-readable description of the action.
        approvers: List of approver aliases/emails.
        approval_type: One of destructive_action, tf_merge, go_no_go, policy_violation, error_escalation.
    """
    from app.coordination_agent.state import ApprovalRequest

    store = _store()
    req = ApprovalRequest(
        execution_id=execution_id,
        task_key=task_key,
        action_type=approval_type,  # type: ignore[arg-type]
        action_description=action_summary,
        approvers=approvers,
        requested_by="coordination_agent",
    )
    approval_id = store.create_approval(req)
    store.update_execution_status(execution_id, "awaiting_approval")
    return {"approval_id": approval_id, "status": "pending", "action": "wait_for_approval"}


@tool
def update_task_status(execution_id: str, task_key: str, status: str, routed_to: str, result: str = "") -> dict:
    """Transition a task's status in DynamoDB. Always specify routed_to.

    Args:
        execution_id: Current DR execution ID.
        task_key: Task key in format 'Stage#NNNN'.
        status: Target status (running, done, failed, skipped).
        routed_to: REQUIRED. The sub-agent handling this task: readiness_agent, code_agent, infra_agent, validation_agent, or approval_gate.
        result: Optional result description.
    """
    store = _store()
    task = store.get_task(execution_id, task_key)
    if not task:
        return {"error": f"Task {task_key} not found"}

    extra = {}
    if result:
        extra["result"] = {"summary": result}
    if routed_to:
        extra["routed_to"] = routed_to

    success = store.transition_task(execution_id, task_key, task.status, status, **extra)  # type: ignore[arg-type]
    return {"task_key": task_key, "status": status, "routed_to": routed_to, "transitioned": success}


@tool
def update_execution_status(execution_id: str, status: str) -> dict:
    """Update the overall execution status.

    Args:
        execution_id: Current DR execution ID.
        status: Target status (running, awaiting_approval, done, failed, aborted).
    """
    store = _store()
    store.update_execution_status(execution_id, status)  # type: ignore[arg-type]
    return {"execution_id": execution_id, "status": status}


@tool
def get_execution_state(execution_id: str) -> dict:
    """Read the current execution and task statuses.

    Args:
        execution_id: Current DR execution ID.
    """
    store = _store()
    execution = store.get_execution(execution_id)
    if not execution:
        return {"error": f"Execution {execution_id} not found"}

    pending = store.get_pending_tasks(execution_id)
    return {
        "execution_id": execution_id,
        "status": execution.status,
        "pending_task_count": len(pending),
        "pending_tasks": [{"task_key": t.task_key, "work_item": t.work_item_raw} for t in pending],
    }
