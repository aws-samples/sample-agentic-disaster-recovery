"""Traces router — agent execution trace views.

Serves HTML fragments for agent execution traces, fetched from the
AgentCore Observability API (with DynamoDB fallback). These fragments
are loaded via HTMX in the workflow detail trace panel.
"""

import logging
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse

from middleware.auth import User, get_current_user
from services.error_service import create_error_response
from services.trace_service import TraceNotFoundError, TraceService, TraceServiceError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/traces", tags=["traces"])

from template_engine import templates

trace_service = TraceService()


@router.get("/{workflow_id}", response_class=HTMLResponse)
async def get_traces(request: Request, workflow_id: str, user: Optional[User] = Depends(get_current_user)):
    """Render the agent traces HTML fragment for a given workflow.

    Fetches all trace entries for the workflow from the TraceService,
    grouped by agent and sorted chronologically. Returns a rendered
    trace panel partial template. Returns a 404 if the workflow has
    no traces, or a 503 if the trace service is unavailable.
    """
    user_email = user.email if user else "anonymous"

    logger.info(
        "Traces requested for workflow",
        extra={"workflow_id": workflow_id, "user": user_email, "action": "get_traces"},
    )

    try:
        trace_groups = await trace_service.get_traces(workflow_id)
    except TraceServiceError as exc:
        logger.error(
            "Failed to fetch traces for workflow",
            extra={
                "workflow_id": workflow_id,
                "user": user_email,
                "action": "get_traces",
                "error": str(exc),
                "error_type": type(exc).__name__,
            },
        )
        return create_error_response(
            request,
            503,
            message="Unable to load traces.",
            detail="The trace service may be temporarily unavailable.",
            suggested_action="Please try again later.",
        )

    if not trace_groups:
        logger.info(
            "No traces available for workflow",
            extra={"workflow_id": workflow_id, "user": user_email},
        )
        return HTMLResponse(
            '<p class="info-text">No agent traces available yet. '
            "Traces will appear as agents execute tool calls during the workflow.</p>",
            status_code=200,
        )

    return templates.TemplateResponse(
        "partials/trace_panel.html",
        {
            "request": request,
            "workflow_id": workflow_id,
            "trace_groups": trace_groups,
        },
    )


@router.get("/{workflow_id}/{trace_id}", response_class=HTMLResponse)
async def get_trace_detail(request: Request, workflow_id: str, trace_id: str, user: Optional[User] = Depends(get_current_user)):
    """Render the trace detail HTML fragment for a single trace entry.

    Fetches the full trace entry (including complete input/output payloads)
    from the TraceService and renders the trace detail partial. Returns a
    404 if the trace entry is not found, or a 503 if the trace service is
    unavailable.
    """
    user_email = user.email if user else "anonymous"

    logger.info(
        "Trace detail requested",
        extra={"workflow_id": workflow_id, "trace_id": trace_id, "user": user_email, "action": "get_trace_detail"},
    )

    try:
        trace_entry = await trace_service.get_trace_detail(trace_id)
    except TraceNotFoundError:
        logger.warning(
            "Trace entry not found",
            extra={"workflow_id": workflow_id, "trace_id": trace_id, "user": user_email, "action": "get_trace_detail"},
        )
        return create_error_response(
            request,
            404,
            message="Trace entry not found.",
            detail="The requested trace entry does not exist or has been removed.",
            suggested_action="Return to the trace list and select a different entry.",
        )
    except TraceServiceError as exc:
        logger.error(
            "Failed to fetch trace detail",
            extra={
                "workflow_id": workflow_id,
                "trace_id": trace_id,
                "user": user_email,
                "action": "get_trace_detail",
                "error": str(exc),
                "error_type": type(exc).__name__,
            },
        )
        return create_error_response(
            request,
            503,
            message="Unable to load trace detail.",
            detail="The trace service may be temporarily unavailable.",
            suggested_action="Please try again later.",
        )

    return templates.TemplateResponse(
        "partials/trace_detail.html",
        {
            "request": request,
            "workflow_id": workflow_id,
            "trace_entry": trace_entry,
        },
    )
