"""Workflows router — trigger and view DR workflows.

Handles workflow triggering (failover/failback) and workflow detail page
rendering for the DR Control Panel.
"""

import logging
import uuid
from typing import Optional

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from middleware.auth import User, require_auth, check_app_authorization, get_current_user
from services.dynamo_service import DynamoService
from services.error_service import create_error_response
from services.agent_service import (
    AgentService,
    AgentInvocationError,
    CircuitBreakerOpenError,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workflows", tags=["workflows"])

from template_engine import templates

dynamo_service = DynamoService()
agent_service = AgentService()


@router.post("/trigger")
async def trigger_workflow(
    request: Request,
    app_id: str = Form(...),
    workflow_type: str = Form(...),
    target_region: str = Form(...),
    scenario: str = Form(default="dr_event"),
    user: User = Depends(require_auth),
):
    """Trigger a new DR workflow (failover or failback).

    Creates an execution in DynamoDB, invokes the Coordination Agent with
    the start_dr payload, and redirects to the workflow detail page.
    """
    triggered_by = user.email

    logger.info(
        "Workflow trigger requested",
        extra={
            "app_id": app_id,
            "workflow_type": workflow_type,
            "target_region": target_region,
            "triggered_by": triggered_by,
        },
    )

    # Step 1: Retrieve application metadata and authorize user
    try:
        application = await dynamo_service.get_application(app_id)
    except ValueError:
        return create_error_response(
            request, 404,
            message="Application not found.",
            suggested_action="Please select a valid application from the dropdown.",
        )

    # Step 2: Validate user is authorized
    authorized = await check_app_authorization(user, app_id)
    if not authorized:
        logger.warning(
            "Unauthorized workflow trigger attempt",
            extra={"app_id": app_id, "triggered_by": triggered_by},
        )
        return create_error_response(
            request, 403,
            message="Access denied.",
            detail="You are not authorized to trigger DR workflows for this application.",
            suggested_action="Contact your administrator to request access.",
        )

    # Step 3: Validate no active execution exists
    try:
        active_exec_id = await _get_active_execution_for_app(app_id)
        if active_exec_id is not None:
            return create_error_response(
                request, 409,
                message="A workflow is already active for this application.",
                suggested_action=f"View the active workflow at /workflows/{active_exec_id} or wait for it to complete.",
            )
    except Exception as exc:
        logger.error("Error checking active executions", extra={"app_id": app_id, "error": str(exc)}, exc_info=True)
        return _render_trigger_error(
            request=request,
            error_message="Failed to verify workflow status.",
            error_detail="Please try again in a few moments.",
            app_id=app_id, workflow_type=workflow_type,
            target_region=target_region, triggered_by=triggered_by,
            status_code=503,
        )

    # Step 4: Create execution in DynamoDB
    execution_id = f"exec-{uuid.uuid4().hex[:12]}"

    # Use the scenario from the form (validated against allowed values)
    valid_scenarios = {"dr_event", "annual_test", "initial_test", "migration"}
    if scenario not in valid_scenarios:
        scenario = "dr_event"

    try:
        # Update registry state to reflect in-progress
        await dynamo_service.update_app_state(app_id, "failover_in_progress")
    except Exception as exc:
        logger.error("Failed to update app state", extra={"execution_id": execution_id, "error": str(exc)}, exc_info=True)

    # Step 5: Invoke the Coordination Agent
    try:
        await agent_service.trigger_workflow(
            app_id=app_id,
            workflow_type=workflow_type,
            target_region=target_region,
            workflow_id=execution_id,
            triggered_by=triggered_by,
            scenario=scenario,
        )
    except CircuitBreakerOpenError:
        return _render_trigger_error(
            request=request,
            error_message="The agent service is temporarily unavailable.",
            error_detail="The system will automatically retry in 30 seconds.",
            app_id=app_id, workflow_type=workflow_type,
            target_region=target_region, triggered_by=triggered_by,
            status_code=503,
        )
    except AgentInvocationError:
        return _render_trigger_error(
            request=request,
            error_message="Failed to reach the Coordination Agent. The workflow was created but could not be started.",
            error_detail="You can retry or check the workflow detail page for status.",
            app_id=app_id, workflow_type=workflow_type,
            target_region=target_region, triggered_by=triggered_by,
            status_code=502,
        )

    logger.info("Workflow triggered successfully", extra={"execution_id": execution_id, "app_id": app_id})

    # Return HX-Redirect header for HTMX to follow
    return HTMLResponse(
        content="",
        status_code=200,
        headers={"HX-Redirect": f"/workflows/{execution_id}"},
    )


@router.get("/{workflow_id}/progress", response_class=HTMLResponse)
async def workflow_progress(
    request: Request,
    workflow_id: str,
    user: Optional[User] = Depends(get_current_user),
):
    """Return just the workflow progress HTML partial for fallback polling."""
    try:
        workflow = await dynamo_service.get_workflow_state(workflow_id)
    except ValueError:
        return HTMLResponse(
            '<p style="color: var(--color-text-muted); font-size: 0.875rem;">Workflow not found.</p>',
            status_code=404,
        )
    except Exception:
        return HTMLResponse(
            '<p style="color: var(--color-text-muted); font-size: 0.875rem;">Failed to load. Retrying…</p>',
            status_code=503,
        )

    template = templates.get_template("partials/workflow_progress.html")
    html = template.render(workflow=workflow)
    return HTMLResponse(html)


@router.get("/{workflow_id}", response_class=HTMLResponse)
async def workflow_detail(
    request: Request,
    workflow_id: str,
    user: Optional[User] = Depends(get_current_user),
):
    """Render the full workflow detail page."""
    import asyncio as _asyncio

    # The coordinator creates the execution row asynchronously after invocation.
    # Retry briefly if not found yet.
    workflow = None
    for _attempt in range(10):
        try:
            workflow = await dynamo_service.get_workflow_state(workflow_id)
            break
        except ValueError:
            if _attempt < 9:
                await _asyncio.sleep(3)
                continue
            return templates.TemplateResponse(
                "pages/workflow_not_found.html",
                {"request": request, "workflow_id": workflow_id},
                status_code=404,
            )
        except Exception as exc:
            logger.error("Failed to fetch workflow state", extra={"workflow_id": workflow_id, "error": str(exc)}, exc_info=True)
            return create_error_response(
                request, 503,
                message="Failed to load workflow details.",
                suggested_action="Please try again in a few moments.",
            )

    active_step = workflow.active_step()
    has_pending_approval = workflow.has_pending_approval()
    elapsed_display = _format_elapsed(workflow.elapsed_time())

    return templates.TemplateResponse(
        "pages/workflow_detail.html",
        {
            "request": request,
            "user": user,
            "workflow": workflow,
            "active_step": active_step,
            "has_pending_approval": has_pending_approval,
            "elapsed_display": elapsed_display,
            "read_only": False,
        },
    )


def _render_trigger_error(
    request: Request,
    error_message: str,
    error_detail: str,
    app_id: str,
    workflow_type: str,
    target_region: str,
    triggered_by: str,
    status_code: int = 500,
) -> HTMLResponse:
    """Render the trigger error partial with a retry button."""
    return templates.TemplateResponse(
        request,
        "partials/trigger_error.html",
        context={
            "error_message": error_message,
            "error_detail": error_detail,
            "app_id": app_id,
            "workflow_type": workflow_type,
            "target_region": target_region,
            "triggered_by": triggered_by,
        },
        status_code=status_code,
    )


def _format_elapsed(seconds: float) -> str:
    """Format elapsed seconds into a human-readable string."""
    if seconds < 0:
        return "0s"
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    parts = []
    if hours > 0:
        parts.append(f"{hours}h")
    if minutes > 0:
        parts.append(f"{minutes}m")
    if secs > 0 or not parts:
        parts.append(f"{secs}s")
    return " ".join(parts)


async def _get_active_execution_for_app(app_id: str) -> Optional[str]:
    """Check if an active execution exists for the given application."""
    executions, _ = await dynamo_service.get_workflow_history(app_id)
    for ex in executions:
        if ex.status in ("pending", "running", "awaiting_approval"):
            return ex.execution_id
    return None
