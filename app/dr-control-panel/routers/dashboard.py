"""Dashboard router — main landing page for the DR Control Panel.

Renders the application selection dropdown, metadata display, and
workflow trigger controls. Requires authentication.
"""

import logging
from typing import Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from middleware.auth import User, get_current_user, require_auth
from services.dynamo_service import DynamoService
from services.error_service import create_error_response

logger = logging.getLogger(__name__)

router = APIRouter(tags=["dashboard"])

from template_engine import templates

dynamo_service = DynamoService()


@router.get("/", response_class=HTMLResponse)
async def dashboard(request: Request, user: User = Depends(require_auth)):
    """Render the main dashboard page with application list.

    Requires authentication — unauthenticated users are redirected to login.
    """
    user_email = user.email

    try:
        applications = await dynamo_service.get_applications()
    except Exception as exc:
        logger.error(
            "Failed to fetch applications for dashboard",
            extra={"user": user_email, "action": "load_dashboard", "error": str(exc)},
            exc_info=True,
        )
        applications = []

    # Check if any application has an active execution (in-progress state)
    active_workflow = None
    for app in applications:
        try:
            history, _ = await dynamo_service.get_workflow_history(app.app_id)
            for ex in history:
                if ex.status in ("pending", "running", "awaiting_approval"):
                    active_workflow = ex
                    break
        except Exception as exc:
            logger.error(
                "Failed to check active execution for app",
                extra={"user": user_email, "app_id": app.app_id, "error": str(exc)},
                exc_info=True,
            )
        if active_workflow:
            break

    return templates.TemplateResponse(
        "dashboard.html",
        {
            "request": request,
            "user": user,
            "applications": applications,
            "active_workflow": active_workflow,
        },
    )


@router.get("/app/{app_id}/metadata", response_class=HTMLResponse)
async def app_metadata(request: Request, app_id: str, user: User = Depends(require_auth)):
    """Return the app_metadata partial for HTMX swap on dropdown change."""
    # Redirect direct browser visits to the dashboard
    if not request.headers.get("HX-Request"):
        return RedirectResponse(url="/", status_code=303)
    user_email = user.email

    try:
        app = await dynamo_service.get_application(app_id)
    except ValueError:
        return create_error_response(
            request, 404,
            message="Application not found.",
            suggested_action="Select a different application from the dropdown.",
        )
    except Exception as exc:
        logger.error(
            "Failed to fetch application metadata",
            extra={"user": user_email, "app_id": app_id, "error": str(exc)},
            exc_info=True,
        )
        return create_error_response(
            request, 500,
            message="Failed to load application metadata.",
            suggested_action="Please try again in a few moments.",
        )

    # Check for an active execution
    active_workflow_id = None
    if app.current_state in ("failover_in_progress", "failback_in_progress"):
        try:
            history, _ = await dynamo_service.get_workflow_history(app_id)
            for ex in history:
                if ex.status in ("pending", "running", "awaiting_approval"):
                    active_workflow_id = ex.execution_id
                    break
        except Exception:
            pass

    return templates.TemplateResponse(
        "partials/app_metadata.html",
        {
            "request": request,
            "app": app,
            "active_workflow_id": active_workflow_id,
        },
    )


@router.get("/active", response_class=HTMLResponse)
async def active_workflow(request: Request, user: User = Depends(require_auth)):
    """Show all active workflows, or a 'no active workflow' page."""
    try:
        applications = await dynamo_service.get_applications()
    except Exception:
        applications = []

    active_workflows = []
    for app in applications:
        try:
            history, _ = await dynamo_service.get_workflow_history(app.app_id)
            for ex in history:
                if ex.status in ("pending", "running", "awaiting_approval"):
                    active_workflows.append({"execution": ex, "app": app})
        except Exception:
            pass

    if not active_workflows:
        return templates.TemplateResponse(
            "pages/no_active_workflow.html",
            {"request": request, "user": user},
        )

    # Always show list
    return templates.TemplateResponse(
        "pages/active_workflows.html",
        {"request": request, "user": user, "active_workflows": active_workflows},
    )
