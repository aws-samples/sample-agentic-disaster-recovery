"""DynamoDB service layer for the DR Control Panel.

Provides async read/write operations against the coordinator's three-table
schema (dr_executions, dr_tasks, dr_approvals) plus the Application Registry
table using aioboto3.
"""

import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

import aioboto3
from botocore.exceptions import ClientError

from config import get_settings
from models.approval import Approval
from models.registry import AppRegistryEntry
from models.workflow import (
    Execution,
    ExecutionSummary,
    TaskRow,
    WorkflowView,
)

logger = logging.getLogger(__name__)

APPROVALS_GSI_NAME = "executionId-status-index"
EXECUTIONS_STATUS_GSI = "status-startedAt-index"


class DynamoService:
    """Async DynamoDB operations for the coordinator's three-table schema.

    Tables:
    - dr_executions: one row per DR execution (execution_id PK)
    - dr_tasks: one row per task (execution_id PK, task_key SK)
    - dr_approvals: one row per approval (approval_id PK, GSI on execution_id+status)
    - dr-application-registry: app metadata (app_id PK)
    """

    def __init__(self) -> None:
        settings = get_settings()
        self._executions_table_name = settings.EXECUTIONS_TABLE_NAME
        self._tasks_table_name = settings.TASKS_TABLE_NAME
        self._approvals_table_name = settings.APPROVALS_TABLE_NAME
        self._registry_table_name = settings.REGISTRY_TABLE_NAME
        self._region = settings.REGION
        self._session = aioboto3.Session()

    def _resource(self):
        """Return an async context manager for a DynamoDB resource."""
        return self._session.resource("dynamodb", region_name=self._region)

    # ------------------------------------------------------------------
    # Application Registry operations
    # ------------------------------------------------------------------

    async def get_applications(self) -> list[AppRegistryEntry]:
        """Scan the application registry table and return all entries."""
        try:
            async with self._resource() as dynamodb:
                table = await dynamodb.Table(self._registry_table_name)
                items: list[dict] = []
                response = await table.scan()
                items.extend(response.get("Items", []))

                while "LastEvaluatedKey" in response:
                    response = await table.scan(
                        ExclusiveStartKey=response["LastEvaluatedKey"]
                    )
                    items.extend(response.get("Items", []))
        except Exception as exc:
            logger.error(
                "Failed to scan application registry",
                extra={"action": "get_applications", "error": str(exc)},
                exc_info=True,
            )
            raise

        return [AppRegistryEntry.model_validate(item) for item in items]

    async def get_application(self, app_id: str) -> AppRegistryEntry:
        """Get a single application from the registry by partition key."""
        try:
            async with self._resource() as dynamodb:
                table = await dynamodb.Table(self._registry_table_name)
                response = await table.get_item(Key={"app_id": app_id})
        except Exception as exc:
            logger.error(
                "Failed to get application from registry",
                extra={"action": "get_application", "app_id": app_id, "error": str(exc)},
                exc_info=True,
            )
            raise

        item = response.get("Item")
        if item is None:
            raise ValueError(f"Application not found: {app_id}")

        return AppRegistryEntry.model_validate(item)

    async def create_application(self, entry: AppRegistryEntry) -> None:
        """Create a new application entry in the registry with conditional write.

        Uses attribute_not_exists(app_id) to prevent overwriting existing entries.
        Sets current_state to "primary_active" and created_at to current UTC time.

        Args:
            entry: The application registry entry to create.

        Raises:
            DuplicateApplicationError: If an entry with the same app_id already exists.
        """
        from models.onboarding import DuplicateApplicationError

        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

        # Build the item, overriding current_state and created_at
        item = entry.model_dump(exclude_none=True)
        item["current_state"] = "primary_active"
        item["created_at"] = now

        try:
            async with self._resource() as dynamodb:
                table = await dynamodb.Table(self._registry_table_name)
                await table.put_item(
                    Item=item,
                    ConditionExpression="attribute_not_exists(app_id)",
                )
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise DuplicateApplicationError(entry.app_id)
            raise
        except Exception as exc:
            logger.error(
                "Failed to create application in registry",
                extra={
                    "action": "create_application",
                    "app_id": entry.app_id,
                    "error": str(exc),
                },
                exc_info=True,
            )
            raise

        logger.info(
            "Application created in registry",
            extra={"app_id": entry.app_id, "created_at": now},
        )

    # ------------------------------------------------------------------
    # Execution operations (dr_executions table)
    # ------------------------------------------------------------------

    async def get_execution(self, execution_id: str) -> Execution:
        """Get a single execution by execution_id.

        Raises:
            ValueError: If the execution is not found.
        """
        try:
            async with self._resource() as dynamodb:
                table = await dynamodb.Table(self._executions_table_name)
                response = await table.get_item(Key={"execution_id": execution_id})
        except Exception as exc:
            logger.error(
                "Failed to get execution",
                extra={"action": "get_execution", "execution_id": execution_id, "error": str(exc)},
                exc_info=True,
            )
            raise

        item = response.get("Item")
        if item is None:
            raise ValueError(f"Execution not found: {execution_id}")

        return Execution.model_validate(item)

    async def get_workflow_state(self, workflow_id: str) -> WorkflowView:
        """Get the full workflow view (execution + tasks) by execution_id.

        This is the main method used by routers to fetch a complete workflow
        for rendering. Returns a WorkflowView composite model.

        Raises:
            ValueError: If the execution is not found.
        """
        execution = await self.get_execution(workflow_id)
        tasks = await self.get_tasks_for_execution(workflow_id)

        return WorkflowView(execution=execution, tasks=tasks)

    async def create_execution(
        self,
        execution_id: str,
        app_id: str,
        scenario: str,
        app_registry_snapshot: dict,
        plan_s3_uri: Optional[str] = None,
        triggered_by: str = "system",
    ) -> str:
        """Create a new execution row in dr_executions.

        Returns the execution_id.
        """
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

        item = {
            "execution_id": execution_id,
            "app_id": app_id,
            "scenario": scenario,
            "status": "pending",
            "started_at": now,
            "app_registry_snapshot": {
                **app_registry_snapshot,
                "triggered_by": triggered_by,
            },
        }
        if plan_s3_uri:
            item["mrdr_plan_s3_uri"] = plan_s3_uri

        try:
            async with self._resource() as dynamodb:
                table = await dynamodb.Table(self._executions_table_name)
                await table.put_item(
                    Item=item,
                    ConditionExpression="attribute_not_exists(execution_id)",
                )
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                logger.warning(
                    "Execution already exists (idempotent)",
                    extra={"execution_id": execution_id},
                )
                return execution_id
            raise
        except Exception as exc:
            logger.error(
                "Failed to create execution",
                extra={"action": "create_execution", "execution_id": execution_id, "error": str(exc)},
                exc_info=True,
            )
            raise

        return execution_id

    # ------------------------------------------------------------------
    # Task operations (dr_tasks table)
    # ------------------------------------------------------------------

    async def get_tasks_for_execution(self, execution_id: str) -> list[TaskRow]:
        """Query all tasks for an execution, ordered by stage then sno."""
        try:
            async with self._resource() as dynamodb:
                table = await dynamodb.Table(self._tasks_table_name)
                response = await table.query(
                    KeyConditionExpression="execution_id = :eid",
                    ExpressionAttributeValues={":eid": execution_id},
                )
                items = response.get("Items", [])

                while "LastEvaluatedKey" in response:
                    response = await table.query(
                        KeyConditionExpression="execution_id = :eid",
                        ExpressionAttributeValues={":eid": execution_id},
                        ExclusiveStartKey=response["LastEvaluatedKey"],
                    )
                    items.extend(response.get("Items", []))
        except Exception as exc:
            logger.error(
                "Failed to query tasks for execution",
                extra={"action": "get_tasks", "execution_id": execution_id, "error": str(exc)},
                exc_info=True,
            )
            raise

        tasks = [TaskRow.model_validate(item) for item in items]

        # Sort by logical execution order: Pre-requisite first, then MRDR, then MRDR-Failback
        stage_order = {"Pre-requisite": 0, "MRDR": 1, "MRDR-Failback": 2}
        tasks.sort(key=lambda t: (stage_order.get(t.stage, 99), t.sno))

        return tasks

    # ------------------------------------------------------------------
    # Approval operations (dr_approvals table)
    # ------------------------------------------------------------------

    async def get_pending_approval(self, execution_id: str) -> Optional[Approval]:
        """Query the GSI for PENDING approvals tied to an execution.

        Returns the first pending approval found, or None.
        """
        try:
            async with self._resource() as dynamodb:
                table = await dynamodb.Table(self._approvals_table_name)
                response = await table.query(
                    IndexName=APPROVALS_GSI_NAME,
                    KeyConditionExpression="execution_id = :eid AND #s = :status",
                    ExpressionAttributeNames={"#s": "status"},
                    ExpressionAttributeValues={
                        ":eid": execution_id,
                        ":status": "PENDING",
                    },
                )
        except Exception as exc:
            logger.error(
                "Failed to query pending approvals",
                extra={"action": "get_pending_approval", "execution_id": execution_id, "error": str(exc)},
                exc_info=True,
            )
            raise

        items = response.get("Items", [])
        if not items:
            return None

        return Approval.model_validate(items[0])

    async def get_approval(self, approval_id: str) -> Optional[Approval]:
        """Get a single approval by approval_id."""
        try:
            async with self._resource() as dynamodb:
                table = await dynamodb.Table(self._approvals_table_name)
                response = await table.get_item(Key={"approval_id": approval_id})
        except Exception as exc:
            logger.error(
                "Failed to get approval",
                extra={"action": "get_approval", "approval_id": approval_id, "error": str(exc)},
                exc_info=True,
            )
            raise

        item = response.get("Item")
        if not item:
            return None

        return Approval.model_validate(item)

    async def submit_approval_decision(
        self,
        workflow_id: str,
        decision: str,
        reason: Optional[str],
        user: str,
    ) -> None:
        """Record an approval decision on a PENDING approval.

        Finds the pending approval for the execution and updates it.

        Args:
            workflow_id: The execution_id (workflow_id alias).
            decision: Either "APPROVED" or "REJECTED".
            reason: Required explanation when decision is REJECTED.
            user: Identity of the user making the decision.

        Raises:
            ValueError: If no pending approval is found.
        """
        # Map lowercase decisions to uppercase for DDB
        ddb_decision = decision.upper()

        approval = await self.get_pending_approval(workflow_id)
        if approval is None:
            raise ValueError(f"No pending approval found for execution: {workflow_id}")

        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

        try:
            async with self._resource() as dynamodb:
                table = await dynamodb.Table(self._approvals_table_name)
                await table.update_item(
                    Key={"approval_id": approval.approval_id},
                    UpdateExpression=(
                        "SET #s = :decision, decided_at = :now, "
                        "decided_by = :user, decision_reason = :reason"
                    ),
                    ExpressionAttributeNames={"#s": "status"},
                    ExpressionAttributeValues={
                        ":decision": ddb_decision,
                        ":now": now,
                        ":user": user,
                        ":reason": reason,
                        ":pending": "PENDING",
                    },
                    ConditionExpression="attribute_exists(approval_id) AND #s = :pending",
                )
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise ValueError(
                    f"Approval {approval.approval_id} is no longer pending (concurrent decision)"
                )
            raise
        except Exception as exc:
            logger.error(
                "Failed to submit approval decision",
                extra={
                    "action": "submit_approval_decision",
                    "workflow_id": workflow_id,
                    "approval_id": approval.approval_id,
                    "error": str(exc),
                },
                exc_info=True,
            )
            raise

        logger.info(
            "Approval decision submitted",
            extra={
                "workflow_id": workflow_id,
                "approval_id": approval.approval_id,
                "decision": ddb_decision,
                "user": user,
            },
        )

        # Notify approval contacts
        from services.notification_service import notification_service

        await notification_service.notify_approval_decision(
            workflow_id=workflow_id,
            app_id=approval.execution_id or workflow_id,
            step_name=approval.task_key or "unknown",
            gate_type=approval.action_type,
            decision=decision,
            decided_by=user,
            rejection_reason=reason,
        )

    # ------------------------------------------------------------------
    # Workflow History operations (queries dr_executions)
    # ------------------------------------------------------------------

    async def get_workflow_history(
        self,
        app_id: str,
        limit: int = 50,
        exclusive_start_key: Optional[dict] = None,
    ) -> tuple[list[ExecutionSummary], Optional[dict]]:
        """Scan executions filtered by app_id, most recent first.

        Returns a tuple of (execution summaries, last_evaluated_key).
        """
        async with self._resource() as dynamodb:
            table = await dynamodb.Table(self._executions_table_name)

            # Use scan with filter since we don't have an app_id GSI on executions
            scan_kwargs = {
                "FilterExpression": "app_id = :app_id",
                "ExpressionAttributeValues": {":app_id": app_id},
                "Limit": limit * 3,  # Over-fetch to account for filter
            }

            if exclusive_start_key:
                scan_kwargs["ExclusiveStartKey"] = exclusive_start_key

            try:
                response = await table.scan(**scan_kwargs)
            except Exception as exc:
                logger.error(
                    "Failed to query execution history",
                    extra={"action": "get_workflow_history", "app_id": app_id, "error": str(exc)},
                    exc_info=True,
                )
                raise

            items = response.get("Items", [])
            last_evaluated_key = response.get("LastEvaluatedKey")

        # Sort by started_at descending
        items.sort(key=lambda x: x.get("started_at", ""), reverse=True)
        items = items[:limit]

        summaries = [ExecutionSummary.model_validate(item) for item in items]
        return summaries, last_evaluated_key

    # ------------------------------------------------------------------
    # Report flag (kept for backward compat with report generation)
    # ------------------------------------------------------------------

    async def update_dr_report_generated(self, workflow_id: str) -> None:
        """Set a report_generated flag on the execution metadata."""
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

        try:
            async with self._resource() as dynamodb:
                table = await dynamodb.Table(self._executions_table_name)
                await table.update_item(
                    Key={"execution_id": workflow_id},
                    UpdateExpression="SET dr_report_generated = :val, ended_at = :now",
                    ExpressionAttributeValues={":val": True, ":now": now},
                    ConditionExpression="attribute_exists(execution_id)",
                )
        except ClientError as e:
            if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise ValueError(f"Execution not found: {workflow_id}")
            raise
        except Exception as exc:
            logger.error(
                "Failed to update dr_report_generated",
                extra={"action": "update_dr_report_generated", "workflow_id": workflow_id, "error": str(exc)},
                exc_info=True,
            )
            raise

    # ------------------------------------------------------------------
    # Registry state update
    # ------------------------------------------------------------------

    async def update_app_state(self, app_id: str, new_state: str) -> None:
        """Update the current_state field on an application registry entry."""
        try:
            async with self._resource() as dynamodb:
                table = await dynamodb.Table(self._registry_table_name)
                await table.update_item(
                    Key={"app_id": app_id},
                    UpdateExpression="SET current_state = :state",
                    ExpressionAttributeValues={":state": new_state},
                )
        except Exception as exc:
            logger.warning(
                "Failed to update app state (non-critical)",
                extra={"app_id": app_id, "new_state": new_state, "error": str(exc)},
            )
