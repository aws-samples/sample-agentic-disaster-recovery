"""Notification service placeholder for approval gate notifications.

This service provides a hook point for sending notifications to application
owners when an approval gate is reached and they are not currently viewing
the Control Panel.

For the prototype, this logs the notification intent. In production, this
would integrate with SES, SNS, or a similar service to send email/SMS
notifications to the approval_contacts listed in the Application Registry.
"""

import logging
from typing import Optional

from models.registry import AppRegistryEntry
from models.workflow import WorkflowView, TaskRow

logger = logging.getLogger(__name__)


class NotificationService:
    """Placeholder notification service for approval gate alerts.

    Production implementation would:
    - Send email via SES to approval_contacts
    - Include workflow context (app_id, gate type, link to Control Panel)
    - Track notification delivery status
    - Implement deduplication to avoid spamming on repeated SSE polls
    """

    def __init__(self) -> None:
        # Track which approvals we've already notified about to avoid duplicates
        self._notified_approvals: set[str] = set()

    async def notify_approval_required(
        self,
        workflow: WorkflowView,
        step: TaskRow,
        app: Optional[AppRegistryEntry] = None,
    ) -> None:
        """Send notification that an approval gate has been reached.

        Called when the SSE stream or a polling check detects a task has
        transitioned to 'awaiting_approval' status.

        Args:
            workflow: The current workflow view.
            step: The task that requires approval.
            app: The application registry entry (for approval_contacts).
        """
        # Deduplication key: execution_id + task_key
        notification_key = f"{workflow.workflow_id}:{step.task_key}"

        if notification_key in self._notified_approvals:
            return

        self._notified_approvals.add(notification_key)

        contacts = app.approval_contacts if app else []

        logger.info(
            "NOTIFICATION: Approval required for workflow",
            extra={
                "action": "notify_approval_required",
                "workflow_id": workflow.workflow_id,
                "app_id": workflow.app_id,
                "task_key": step.task_key,
                "task_name": step.display_name,
                "routed_to": step.routed_to,
                "approval_contacts": contacts,
                "scenario": workflow.scenario,
                "target_region": workflow.target_region,
                "notification_key": notification_key,
            },
        )

        # TODO (production): Replace with actual notification delivery
        # await self._send_email(contacts, workflow, step)
        # await self._send_sns(contacts, workflow, step)

    async def notify_approval_decision(
        self,
        workflow_id: str,
        app_id: str,
        step_name: str,
        gate_type: str,
        decision: str,
        decided_by: str,
        approval_contacts: Optional[list[str]] = None,
        rejection_reason: Optional[str] = None,
    ) -> None:
        """Log notification intent when an approval decision is submitted.

        This is the hook point called from DynamoService.submit_approval_decision
        after a successful decision write. In production, this would send email
        notifications to all approval_contacts informing them of the decision.

        For the prototype, this logs the notification intent with all relevant
        context so the integration point is clear for future SES/SNS implementation.

        Args:
            workflow_id: The workflow that received the decision.
            app_id: The application ID for the workflow.
            step_name: The name of the step that was approved/rejected.
            gate_type: The type of approval gate (stop_primary, infra_apply, go_no_go).
            decision: The decision made ("approved" or "rejected").
            decided_by: Identity of the user who made the decision.
            approval_contacts: List of contacts who would be notified in production.
            rejection_reason: Reason for rejection, if applicable.
        """
        contacts = approval_contacts or []

        logger.info(
            "NOTIFICATION_INTENT: Approval decision submitted — "
            "would notify approval_contacts via email",
            extra={
                "action": "notify_approval_decision",
                "workflow_id": workflow_id,
                "app_id": app_id,
                "step_name": step_name,
                "gate_type": gate_type,
                "decision": decision,
                "decided_by": decided_by,
                "approval_contacts": contacts,
                "rejection_reason": rejection_reason,
                "notification_channel": "email",
                "notification_status": "placeholder_logged",
                # In production, this would be the actual notification payload:
                # "subject": f"DR Approval {decision.title()}: {step_name} for {app_id}",
                # "body": f"The {gate_type} approval gate for workflow {workflow_id} "
                #         f"has been {decision} by {decided_by}."
                #         + (f" Reason: {rejection_reason}" if rejection_reason else ""),
                # "recipients": contacts,
            },
        )

        # TODO (production): Replace with actual notification delivery
        # await self._send_email(
        #     recipients=contacts,
        #     subject=f"DR Approval {decision.title()}: {step_name}",
        #     body=f"Workflow {workflow_id} gate '{gate_type}' was {decision} by {decided_by}.",
        # )

    def clear_notifications(self, workflow_id: str) -> None:
        """Clear tracked notifications for a completed/cancelled workflow.

        Called when a workflow reaches a terminal state to free memory.
        """
        keys_to_remove = {
            key for key in self._notified_approvals if key.startswith(f"{workflow_id}:")
        }
        self._notified_approvals -= keys_to_remove


# Module-level singleton
notification_service = NotificationService()
