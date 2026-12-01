"""Workflow History router — view past DR executions.

Provides the history list page with application filtering, pagination,
and links to historical execution detail views (rendered in read-only mode).
"""

import json
import logging
from base64 import b64decode, b64encode
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import HTMLResponse

from middleware.auth import User, get_current_user, require_auth
from services.dynamo_service import DynamoService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/history", tags=["history"])

from template_engine import templates

dynamo_service = DynamoService()

PAGE_SIZE = 50


def _encode_cursor(last_evaluated_key: dict) -> str:
    """Encode a DynamoDB LastEvaluatedKey as a URL-safe base64 string."""
    return b64encode(json.dumps(last_evaluated_key).encode()).decode()


def _decode_cursor(cursor: str) -> Optional[dict]:
    """Decode a pagination cursor back to a DynamoDB ExclusiveStartKey."""
    try:
        return json.loads(b64decode(cursor.encode()).decode())
    except (ValueError, json.JSONDecodeError):
        return None


@router.get("", response_class=HTMLResponse)
async def history_list(
    request: Request,
    app_id: Optional[str] = Query(None),
    cursor: Optional[str] = Query(None),
    user: User = Depends(require_auth),
):
    """Render the workflow history page."""
    try:
        applications = await dynamo_service.get_applications()
    except Exception:
        applications = []

    exclusive_start_key = None
    if cursor:
        exclusive_start_key = _decode_cursor(cursor)

    workflows = []
    next_cursor: Optional[str] = None

    if app_id:
        try:
            workflows, last_key = await dynamo_service.get_workflow_history(
                app_id, limit=PAGE_SIZE, exclusive_start_key=exclusive_start_key
            )
            if last_key:
                next_cursor = _encode_cursor(last_key)
        except Exception as exc:
            logger.error("Failed to fetch history", extra={"app_id": app_id, "error": str(exc)}, exc_info=True)
    else:
        all_workflows = []
        for app in applications:
            try:
                app_workflows, _ = await dynamo_service.get_workflow_history(app.app_id, limit=PAGE_SIZE)
                all_workflows.extend(app_workflows)
            except Exception:
                pass

        all_workflows.sort(key=lambda w: w.started_at or "", reverse=True)

        page_offset = 0
        if cursor:
            try:
                page_offset = int(cursor)
            except (ValueError, TypeError):
                page_offset = 0

        workflows = all_workflows[page_offset : page_offset + PAGE_SIZE]
        if page_offset + PAGE_SIZE < len(all_workflows):
            next_cursor = str(page_offset + PAGE_SIZE)

    return templates.TemplateResponse(
        "pages/history.html",
        {
            "request": request,
            "user": user,
            "applications": applications,
            "workflows": workflows,
            "selected_app_id": app_id,
            "next_cursor": next_cursor,
            "page_size": PAGE_SIZE,
        },
    )


@router.get("/{workflow_id}", response_class=HTMLResponse)
async def history_detail(
    request: Request,
    workflow_id: str,
    user: Optional[User] = Depends(get_current_user),
):
    """Render a historical workflow detail page in read-only mode."""
    try:
        workflow = await dynamo_service.get_workflow_state(workflow_id)
    except ValueError:
        return templates.TemplateResponse(
            "pages/workflow_not_found.html",
            {"request": request, "workflow_id": workflow_id},
            status_code=404,
        )
    except Exception as exc:
        logger.error("Failed to fetch execution for history", extra={"workflow_id": workflow_id, "error": str(exc)}, exc_info=True)
        from services.error_service import create_error_response
        return create_error_response(
            request, 503,
            message="Failed to load workflow details.",
            suggested_action="Please try again in a few moments.",
        )

    elapsed_display = _format_elapsed(workflow.elapsed_time())
    active_step = workflow.active_step()
    has_pending_approval = workflow.has_pending_approval()

    return templates.TemplateResponse(
        "pages/workflow_detail.html",
        {
            "request": request,
            "workflow": workflow,
            "active_step": active_step,
            "has_pending_approval": has_pending_approval,
            "elapsed_display": elapsed_display,
            "read_only": True,
        },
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
