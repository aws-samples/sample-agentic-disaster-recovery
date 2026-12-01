# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""request_approval MCP Lambda — Path A (blocking-poll) approval gate.

This Lambda is invoked synchronously by sub-agents (today: infra agent)
before destructive AWS operations. It writes a ``PENDING`` row to
``dr_approvals`` and polls until a decision lands (default 5 s interval,
600 s timeout). On timeout, the caller escalates to Path B (return-and-
resume) per the hybrid model in design §6.3 — the coordinator adopts the
existing approval row rather than creating a new one (§6.3.3).

SSE visibility (design §5.4): Path A approvals do NOT appear in the
coordinator's SSE stream. The coordinator only sees the sub-agent's final
``task_completed`` / ``task_failed`` after the sub-agent returns. A UI
wanting real-time visibility must watch the ``dr_approvals`` DDB table
directly via DDB Streams.

Schema (design §5.1.3): the table is a **unified** store for both paths.
Path A writes the narrower original schema plus ``requested_by`` (always
``"infra_agent"`` since that's the sole current caller) and, when the
sub-agent passes them through, ``execution_id`` + ``task_key`` (optional,
backward-compatible). Path B callers populate the remaining fields.

Input (Lambda event):
    action_description: str      — human-readable description (required)
    action_type:        str      — category (default "unknown")
    resource_details:   dict     — structured resource metadata (default {})
    workflow_id:        str      — synonym for execution_id in the v1 schema
    execution_id:       str      — v2 unified-schema field (optional)
    task_key:           str      — v2 unified-schema field (optional)
    requested_by:       str      — defaults to "infra_agent"

Output:
    {"status": "success", "content": [{"type": "text", "text": "APPROVED"}]}
    {"status": "success", "content": [{"type": "text", "text": "REJECTED: <reason>"}]}
    {"status": "error",   "content": [{"type": "text",
        "text": "Approval timed out after <N> seconds. Approval ID: <uuid>"}]}

The timeout message deliberately includes the approval_id so the caller
can parse it out and pass it up the stack for Path B adoption.
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from datetime import datetime, timezone
from typing import Any

import boto3

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


TABLE_NAME = os.environ.get("APPROVAL_TABLE_NAME", "agentic-dr-approvals")
REGION = os.environ.get("REGION", "eu-central-1")
POLL_INTERVAL = int(os.environ.get("POLL_INTERVAL_SECONDS", "5"))
TIMEOUT = int(os.environ.get("APPROVAL_TIMEOUT_SECONDS", "600"))
DEFAULT_REQUESTED_BY = os.environ.get("DEFAULT_REQUESTED_BY", "infra_agent")


# Lazy client construction — side-effect-free import keeps cold start cheap
# and lets tests substitute moto or mocks before accessing the table.
_dynamodb = None
_table = None


def _table_handle():
    global _dynamodb, _table
    if _table is None:
        _dynamodb = boto3.resource("dynamodb", region_name=REGION)
        _table = _dynamodb.Table(TABLE_NAME)
    return _table


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _build_item(
    approval_id: str,
    event: dict[str, Any],
    timestamp: str,
) -> dict[str, Any]:
    """Build the DDB item from the incoming event.

    Populates the unified schema (§5.1.3) where possible while staying
    backward-compatible with v1 consumers:
      * ``workflow_id`` is kept for v1; when absent it falls back to
        ``execution_id``.
      * ``execution_id`` / ``task_key`` are only set when supplied (DDB
        items are sparse; Path B populates them later if this row is
        adopted).
      * ``requested_by`` defaults to "infra_agent" but can be overridden
        for future sub-agents.
    """
    action_description = event["action_description"]
    action_type = event.get("action_type", "unknown")
    resource_details = event.get("resource_details", {})
    workflow_id = event.get("workflow_id")
    execution_id = event.get("execution_id")
    task_key = event.get("task_key")
    requested_by = event.get("requested_by") or DEFAULT_REQUESTED_BY

    # Keep workflow_id populated for v1 consumers; prefer execution_id
    # when both are set.
    effective_workflow_id = workflow_id or execution_id or "no-workflow"

    item: dict[str, Any] = {
        "approval_id": approval_id,
        "workflow_id": effective_workflow_id,
        "action_type": action_type,
        "action_description": action_description,
        "resource_details": json.dumps(resource_details),
        "status": "PENDING",
        "requested_at": timestamp,
        "requested_by": requested_by,
    }
    if execution_id:
        item["execution_id"] = execution_id
    if task_key:
        item["task_key"] = task_key
    # Explicitly store the decision fields as None so poll logic can key
    # off attribute presence without worrying about uninitialised access.
    item["decided_at"] = None
    item["decision_reason"] = None
    return item


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """Create a PENDING approval row and poll until a decision lands.

    Errors are returned as structured envelopes (``status='error'``)
    rather than raised — the caller (a Strands sub-agent) surfaces the
    message text to its LLM which then decides whether to retry.
    """
    try:
        action_description = event["action_description"]
    except KeyError:
        return _error_response(
            "request_approval: 'action_description' is required",
        )

    approval_id = str(uuid.uuid4())
    timestamp = _utcnow_iso()

    item = _build_item(approval_id, event, timestamp)
    logger.info(
        "request_approval: creating approval_id=%s workflow_id=%s action_type=%s "
        "execution_id=%s task_key=%s requested_by=%s",
        approval_id,
        item["workflow_id"],
        item["action_type"],
        item.get("execution_id"),
        item.get("task_key"),
        item["requested_by"],
    )

    try:
        _table_handle().put_item(Item=item)
    except Exception as exc:  # noqa: BLE001 - surface all failures to caller
        logger.exception("request_approval: put_item failed: %s", exc)
        return _error_response(
            f"Failed to create approval request: {type(exc).__name__}: {exc}",
        )

    # Poll for decision.
    elapsed = 0
    while elapsed < TIMEOUT:
        time.sleep(POLL_INTERVAL)
        elapsed += POLL_INTERVAL

        try:
            response = _table_handle().get_item(Key={"approval_id": approval_id})
        except Exception as exc:  # noqa: BLE001 - polling glitches are non-fatal
            logger.warning("request_approval: poll error: %s", exc)
            continue

        item_snapshot = response.get("Item", {})
        status = item_snapshot.get("status", "PENDING")

        if status == "APPROVED":
            logger.info(
                "request_approval: approved approval_id=%s elapsed=%ds",
                approval_id, elapsed,
            )
            return _text_response("APPROVED")
        if status == "REJECTED":
            reason = item_snapshot.get("decision_reason") or "No reason provided"
            logger.info(
                "request_approval: rejected approval_id=%s elapsed=%ds",
                approval_id, elapsed,
            )
            return _text_response(f"REJECTED: {reason}")

    # Timeout. The approval_id is included verbatim so the caller can
    # pattern-match it out and escalate to Path B (§6.3.3).
    logger.warning(
        "request_approval: timeout approval_id=%s (poll_interval=%ds timeout=%ds)",
        approval_id, POLL_INTERVAL, TIMEOUT,
    )
    return _error_response(
        f"Approval timed out after {TIMEOUT} seconds. Approval ID: {approval_id}",
    )


# -- Response shape helpers ------------------------------------------------------------


def _text_response(text: str) -> dict[str, Any]:
    return {
        "status": "success",
        "content": [{"type": "text", "text": text}],
    }


def _error_response(text: str) -> dict[str, Any]:
    return {
        "status": "error",
        "content": [{"type": "text", "text": text}],
    }
