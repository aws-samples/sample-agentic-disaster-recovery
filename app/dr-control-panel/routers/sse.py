"""SSE router — real-time workflow progress streaming.

Provides a Server-Sent Events endpoint that clients connect to for live
workflow state updates. Polls DynamoDB at a configurable interval and emits
events when the workflow state changes.
"""

import asyncio
import logging
from typing import AsyncGenerator, Optional

from fastapi import APIRouter, Cookie, Request
from sse_starlette.sse import EventSourceResponse

from config import get_settings
from middleware.auth import get_current_user
from services.dynamo_service import DynamoService
from services.notification_service import notification_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/sse", tags=["sse"])

dynamo_service = DynamoService()
settings = get_settings()

from template_engine import templates as _templates


def _render_progress_html(workflow) -> str:
    """Render the workflow progress partial to an HTML string."""
    template = _templates.get_template("partials/workflow_progress.html")
    return template.render(workflow=workflow)


def _render_readiness_ready_html(workflow_id: str) -> str:
    """Render an HTML fragment that triggers loading the readiness report."""
    return (
        f'<div id="readiness-report-container"'
        f' hx-get="/reports/readiness/{workflow_id}"'
        f' hx-trigger="load"'
        f' hx-target="this"'
        f' hx-swap="innerHTML">'
        f'<span style="font-size: 0.8125rem; color: var(--color-text-muted);">Loading report…</span>'
        f'</div>'
    )


def _render_validation_ready_html(workflow_id: str) -> str:
    """Render an HTML fragment that triggers loading the validation report."""
    return (
        f'<div id="validation-report-container"'
        f' hx-get="/reports/validation/{workflow_id}"'
        f' hx-trigger="load"'
        f' hx-target="this"'
        f' hx-swap="innerHTML">'
        f'<span style="font-size: 0.8125rem; color: var(--color-text-muted);">Loading report…</span>'
        f'</div>'
    )


async def _workflow_event_generator(
    request: Request,
    workflow_id: str,
    user_email: str = "anonymous",
) -> AsyncGenerator[dict, None]:
    """Poll DynamoDB for workflow state changes and yield SSE events.

    Uses a hash of task statuses for change detection since the coordinator
    schema doesn't have a version counter on the execution row.
    """
    last_state_hash: int | None = None
    readiness_ready_emitted = False
    validation_ready_emitted = False

    def _compute_state_hash(wf) -> int:
        """Compute a hash from execution status + all task statuses."""
        parts = [wf.status]
        parts.extend(t.status for t in wf.steps)
        return hash(tuple(parts))

    while True:
        # Check if client disconnected
        if await request.is_disconnected():
            logger.debug(
                "SSE client disconnected",
                extra={"workflow_id": workflow_id, "user": user_email},
            )
            break

        try:
            workflow = await dynamo_service.get_workflow_state(workflow_id)
        except ValueError:
            yield {"event": "error", "data": "Workflow not found"}
            break
        except Exception as exc:
            logger.error(
                "Error polling workflow state for SSE",
                extra={"workflow_id": workflow_id, "error": str(exc)},
                exc_info=True,
            )
            await asyncio.sleep(settings.SSE_POLL_INTERVAL)
            continue

        current_hash = _compute_state_hash(workflow)

        # Only emit when state changes (or on first poll)
        if last_state_hash is None or current_hash != last_state_hash:
            last_state_hash = current_hash

            progress_html = _render_progress_html(workflow)

            # Check if readiness tasks completed
            if not readiness_ready_emitted:
                readiness_done = any(
                    t.routed_to == "readiness_agent" and t.status == "done"
                    for t in workflow.steps
                )
                if readiness_done:
                    readiness_ready_emitted = True
                    yield {
                        "event": "readiness-ready",
                        "data": _render_readiness_ready_html(workflow_id),
                    }

            # Check if validation tasks completed
            if not validation_ready_emitted:
                validation_done = any(
                    t.routed_to == "validation_agent" and t.status == "done"
                    for t in workflow.steps
                )
                if validation_done:
                    validation_ready_emitted = True
                    yield {
                        "event": "validation-ready",
                        "data": _render_validation_ready_html(workflow_id),
                    }

            # Determine event type based on current state
            if workflow.status in ("done", "failed", "aborted"):
                yield {"event": "workflow-complete", "data": progress_html}
                break
            elif workflow.has_pending_approval():
                pending_task = next(
                    (t for t in workflow.steps if t.status == "awaiting_approval"),
                    None,
                )
                if pending_task:
                    await notification_service.notify_approval_required(
                        workflow=workflow,
                        step=pending_task,
                    )
                # Send progress update for the progress section
                yield {"event": "workflow-update", "data": progress_html}
                # Send approval gate HTML for the approval section
                approval_html = (
                    f'<div hx-get="/approvals/{workflow_id}"'
                    f' hx-trigger="load"'
                    f' hx-target="#approval-gate"'
                    f' hx-swap="innerHTML">'
                    f'<p style="color: var(--color-text-muted); font-size: 0.875rem;">Loading approval details…</p>'
                    f'</div>'
                )
                yield {"event": "approval-pending", "data": approval_html}
            else:
                yield {"event": "workflow-update", "data": progress_html}

        await asyncio.sleep(settings.SSE_POLL_INTERVAL)


@router.get("/workflow/{workflow_id}")
async def workflow_sse_stream(
    request: Request,
    workflow_id: str,
):
    """SSE endpoint for real-time workflow progress updates.

    Event types:
    - workflow-update: Step progress or general state change (HTML fragment).
    - approval-pending: A task is awaiting human approval (HTML fragment).
    - workflow-complete: Workflow reached terminal status (HTML fragment).
    - readiness-ready: Readiness tasks completed (triggers report load).
    - validation-ready: Validation tasks completed (triggers report load).
    - error: An unrecoverable error occurred.
    """
    user = await get_current_user(request)
    user_email = user.email if user else "anonymous"

    logger.info(
        "SSE stream opened",
        extra={"workflow_id": workflow_id, "user": user_email},
    )

    async def _logged_generator():
        try:
            async for event in _workflow_event_generator(request, workflow_id, user_email):
                yield event
        finally:
            logger.info(
                "SSE stream closed",
                extra={"workflow_id": workflow_id, "user": user_email},
            )

    return EventSourceResponse(
        _logged_generator(),
        media_type="text/event-stream",
    )
