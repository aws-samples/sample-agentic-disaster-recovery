"""Approvals router — approval gate interface for DR workflows.

Handles fetching pending approvals and submitting approval/rejection
decisions. Now reads from the standalone dr_approvals table.
"""

import logging
from typing import Optional

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse

from middleware.auth import User, require_auth, check_app_authorization
from services.dynamo_service import DynamoService
from services.error_service import create_error_response

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/approvals", tags=["approvals"])

from template_engine import templates

dynamo_service = DynamoService()


def _approval_error_response(message: str, status_code: int = 500) -> HTMLResponse:
    """Return an error fragment that targets the #approval-error container."""
    return HTMLResponse(
        '<div class="approval-error-message">'
        '<span class="approval-error-icon">⚠</span>'
        f'<span class="approval-error-text">{message}</span>'
        '<button type="button" class="btn-dismiss-error" '
        'onclick="this.parentElement.remove()" aria-label="Dismiss error">'
        "✕</button>"
        "</div>",
        status_code=status_code,
    )


@router.get("/{workflow_id}", response_class=HTMLResponse)
async def get_approval(request: Request, workflow_id: str):
    """Fetch the pending approval for an execution and render the approval gate."""
    try:
        approval = await dynamo_service.get_pending_approval(workflow_id)
    except ValueError:
        return create_error_response(
            request, 404,
            message="Workflow not found.",
            suggested_action="Check the workflow ID or return to the dashboard.",
        )
    except Exception as exc:
        logger.error(
            "Failed to fetch pending approval",
            extra={"workflow_id": workflow_id, "error": str(exc)},
            exc_info=True,
        )
        return create_error_response(
            request, 500,
            message="Failed to load approval information.",
            suggested_action="Please try again in a few moments.",
        )

    if approval is None:
        return HTMLResponse(
            '<div id="approval-gate">'
            '<p class="info-text">No pending approval for this workflow.</p>'
            "</div>"
        )

    return templates.TemplateResponse(
        "partials/approval_gate.html",
        {
            "request": request,
            "workflow_id": workflow_id,
            "approval": approval,
        },
    )


@router.get("/{workflow_id}/reject-form", response_class=HTMLResponse)
async def get_reject_form(request: Request, workflow_id: str):
    """Return the rejection reason form fragment."""
    return templates.TemplateResponse(
        "partials/rejection_form.html",
        {"request": request, "workflow_id": workflow_id},
    )


@router.get("/{workflow_id}/reject-cancel", response_class=HTMLResponse)
async def cancel_reject(request: Request, workflow_id: str):
    """Return the original Reject button (cancels the rejection form)."""
    return HTMLResponse(
        f'<div id="reject-action">'
        f'<button type="button" class="btn btn-reject" '
        f'hx-get="/approvals/{workflow_id}/reject-form" '
        f'hx-target="#reject-action" hx-swap="outerHTML">'
        f"✗ Reject</button></div>"
    )


@router.post("/{workflow_id}/decide", response_class=HTMLResponse)
async def submit_decision(
    request: Request,
    workflow_id: str,
    decision: str = Form(...),
    reason: Optional[str] = Form(default=None),
    auth_user: User = Depends(require_auth),
):
    """Handle approval or rejection decision for a pending approval gate."""
    user = auth_user.email

    # Validate decision value
    if decision not in ("approved", "rejected"):
        return _approval_error_response("Invalid decision. Must be 'approved' or 'rejected'.", 400)

    # Validate rejection reason
    if decision == "rejected":
        if reason is None or reason.strip() == "":
            return _approval_error_response("A rejection reason is required.", 400)
        reason = reason.strip()

    # Verify execution exists by fetching it
    try:
        execution = await dynamo_service.get_execution(workflow_id)
    except ValueError:
        return _approval_error_response("Workflow not found.", 404)
    except Exception:
        return _approval_error_response("Failed to process decision. Please try again.", 500)

    # Validate user is authorized
    try:
        authorized = await check_app_authorization(auth_user, execution.app_id)
        if not authorized:
            return _approval_error_response(
                "Access denied. You are not authorized to approve or reject changes for this application.",
                403,
            )
    except ValueError:
        return _approval_error_response("Application configuration not found.", 500)
    except Exception:
        return _approval_error_response("Failed to verify authorization. Please try again.", 500)

    # Submit the decision to dr_approvals table
    try:
        await dynamo_service.submit_approval_decision(
            workflow_id=workflow_id,
            decision=decision,
            reason=reason,
            user=user,
        )
    except ValueError as exc:
        return _approval_error_response(
            "No pending approval found. It may have already been decided.", 409
        )
    except Exception as exc:
        logger.error("Failed to submit approval decision", extra={"workflow_id": workflow_id, "error": str(exc)}, exc_info=True)
        return _approval_error_response("Failed to record your decision. Please try again.", 500)

    # Return confirmation fragment
    decision_display = "approved" if decision == "approved" else "rejected"
    confirmation_class = "success" if decision == "approved" else "warning"

    return HTMLResponse(
        f'<div id="approval-gate" class="approval-confirmation">'
        f'<div class="approval-{confirmation_class}">'
        f'<p class="approval-decision-text">'
        f"✓ Decision recorded: <strong>{decision_display}</strong> by {user}</p>"
        f"{f'<p class=\"rejection-reason\">Reason: {reason}</p>' if reason else ''}"
        f"<p class=\"info-text\">The workflow will continue processing.</p>"
        f"</div>"
        f"</div>"
    )
