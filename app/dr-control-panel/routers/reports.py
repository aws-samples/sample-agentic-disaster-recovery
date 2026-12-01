"""Reports router — readiness and validation report views, and DR report download.

Serves HTML fragments for readiness and validation reports, parsed from
the workflow state stored in DynamoDB. These fragments are loaded via
HTMX when the corresponding workflow step completes.

Also provides a DR report download endpoint that generates a full
Markdown report and returns it as a file attachment.
"""

import logging
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response

from middleware.auth import User, get_current_user
from models.reports import ReadinessReport, ValidationReport
from services.dynamo_service import DynamoService
from services.error_service import create_error_response
from services.report_service import ReportGenerationError, ReportService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/reports", tags=["reports"])

from template_engine import templates

dynamo_service = DynamoService()
report_service = ReportService(dynamo_service)


@router.get("/dr/{workflow_id}", response_class=HTMLResponse)
async def dr_report_page(request: Request, workflow_id: str, user: Optional[User] = Depends(get_current_user)):
    """Render the DR report download page for a given workflow.

    Shows a generate/download button when the workflow is completed or
    failed, or an informational message if the workflow is still running.
    """
    user_email = user.email if user else "anonymous"

    logger.info(
        "DR report page requested",
        extra={"workflow_id": workflow_id, "user": user_email, "action": "get_dr_report_page"},
    )

    try:
        workflow = await dynamo_service.get_workflow_state(workflow_id)
    except ValueError:
        logger.warning(
            "DR report page requested for unknown workflow",
            extra={"workflow_id": workflow_id, "user": user_email, "action": "get_dr_report_page"},
        )
        return create_error_response(
            request,
            404,
            message="Workflow not found.",
            detail="The requested workflow does not exist.",
            suggested_action="Check the workflow ID or return to the dashboard.",
        )

    return templates.TemplateResponse(
        "pages/report_download.html",
        {
            "request": request,
            "workflow_id": workflow_id,
            "app_id": workflow.app_id,
            "workflow_type": workflow.workflow_type,
            "status": workflow.status,
        },
    )


@router.get("/dr/{workflow_id}/generate")
async def generate_dr_report(request: Request, workflow_id: str, user: Optional[User] = Depends(get_current_user)):
    """Generate and download a post-DR Markdown report for a workflow.

    Calls ReportService to compile the full DR report and returns it as
    a downloadable Markdown file attachment.

    Returns:
        A Response with Content-Disposition: attachment and content-type
        text/markdown containing the generated report.
    """
    user_email = user.email if user else "anonymous"

    logger.info(
        "DR report download requested",
        extra={"workflow_id": workflow_id, "user": user_email, "action": "generate_dr_report"},
    )

    try:
        content = await report_service.generate_dr_report(workflow_id)
    except ValueError:
        logger.warning(
            "DR report requested for unknown workflow",
            extra={"workflow_id": workflow_id, "user": user_email, "action": "generate_dr_report"},
        )
        return create_error_response(
            request,
            404,
            message="Workflow not found.",
            detail="Cannot generate a report for a non-existent workflow.",
            suggested_action="Check the workflow ID or return to the dashboard.",
        )
    except ReportGenerationError as exc:
        logger.error(
            "DR report generation failed",
            extra={
                "workflow_id": workflow_id,
                "user": user_email,
                "action": "generate_dr_report",
                "error": str(exc),
                "error_type": type(exc).__name__,
            },
        )
        return create_error_response(
            request,
            500,
            message="Failed to generate DR report.",
            detail="An error occurred while compiling the report.",
            suggested_action="Please try again later.",
        )

    # Update the dr_report_generated flag in the workflow state
    try:
        await dynamo_service.update_dr_report_generated(workflow_id)
    except Exception as exc:
        logger.warning(
            "Failed to update dr_report_generated flag, report still returned",
            extra={
                "workflow_id": workflow_id,
                "user": user_email,
                "action": "generate_dr_report",
                "error": str(exc),
                "error_type": type(exc).__name__,
            },
        )

    filename = f"dr-report-{workflow_id}.md"

    return Response(
        content=content,
        media_type="text/markdown",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@router.get("/readiness/{workflow_id}", response_class=HTMLResponse)
async def readiness_report(request: Request, workflow_id: str, user: Optional[User] = Depends(get_current_user)):
    """Render the readiness report HTML fragment for a given workflow.

    Fetches the workflow state from DynamoDB, parses the readiness_report
    field into a ReadinessReport model, and renders the readiness report
    partial template. Returns a 404 if the workflow is not found, or a
    204 if no readiness report data is available yet.
    """
    user_email = user.email if user else "anonymous"

    logger.info(
        "Readiness report requested",
        extra={"workflow_id": workflow_id, "user": user_email, "action": "get_readiness_report"},
    )

    # Fetch workflow state
    try:
        workflow = await dynamo_service.get_workflow_state(workflow_id)
    except ValueError:
        logger.warning(
            "Readiness report requested for unknown workflow",
            extra={"workflow_id": workflow_id, "user": user_email, "action": "get_readiness_report"},
        )
        return create_error_response(
            request,
            404,
            message="Workflow not found.",
            detail="Cannot load readiness report for a non-existent workflow.",
            suggested_action="Check the workflow ID or return to the dashboard.",
        )
    except Exception as exc:
        logger.error(
            "Failed to fetch workflow state for readiness report",
            extra={
                "workflow_id": workflow_id,
                "user": user_email,
                "action": "get_readiness_report",
                "error": str(exc),
                "error_type": type(exc).__name__,
            },
            exc_info=True,
        )
        return create_error_response(
            request,
            503,
            message="Failed to load readiness report.",
            detail="The database may be temporarily unavailable.",
            suggested_action="Please try again in a few moments.",
        )

    # Check if readiness report data exists
    if workflow.readiness_report is None:
        logger.info(
            "No readiness report available yet",
            extra={"workflow_id": workflow_id, "user": user_email, "action": "get_readiness_report"},
        )
        return HTMLResponse(
            '<p class="info-text">Readiness report not yet available. '
            "The readiness checks step may still be in progress.</p>",
            status_code=204,
        )

    # Parse the raw dict into the ReadinessReport model
    try:
        report = ReadinessReport.model_validate(workflow.readiness_report)
    except Exception as exc:
        logger.error(
            "Failed to parse readiness report data",
            extra={
                "workflow_id": workflow_id,
                "user": user_email,
                "action": "get_readiness_report",
                "error": str(exc),
                "error_type": type(exc).__name__,
            },
            exc_info=True,
        )
        return create_error_response(
            request,
            500,
            message="Failed to load readiness report.",
            detail="The report data may be malformed.",
            suggested_action="Contact support if this issue persists.",
        )

    # Compute summary stats for the template
    pass_count = sum(1 for c in report.checks if c.status == "PASS")
    fail_count = sum(1 for c in report.checks if c.status == "FAIL")
    warn_count = sum(1 for c in report.checks if c.status == "WARN")

    return templates.TemplateResponse(
        "partials/readiness_report.html",
        {
            "request": request,
            "report": report,
            "workflow_id": workflow_id,
            "pass_count": pass_count,
            "fail_count": fail_count,
            "warn_count": warn_count,
        },
    )


@router.get("/validation/{workflow_id}", response_class=HTMLResponse)
async def validation_report(request: Request, workflow_id: str, user: Optional[User] = Depends(get_current_user)):
    """Render the validation report HTML fragment for a given workflow.

    Fetches the workflow state from DynamoDB, parses the validation_report
    field into a ValidationReport model, and renders the validation report
    partial template. Returns a 404 if the workflow is not found, or a
    204 if no validation report data is available yet.
    """
    user_email = user.email if user else "anonymous"

    logger.info(
        "Validation report requested",
        extra={"workflow_id": workflow_id, "user": user_email, "action": "get_validation_report"},
    )

    # Fetch workflow state
    try:
        workflow = await dynamo_service.get_workflow_state(workflow_id)
    except ValueError:
        logger.warning(
            "Validation report requested for unknown workflow",
            extra={"workflow_id": workflow_id, "user": user_email, "action": "get_validation_report"},
        )
        return create_error_response(
            request,
            404,
            message="Workflow not found.",
            detail="Cannot load validation report for a non-existent workflow.",
            suggested_action="Check the workflow ID or return to the dashboard.",
        )
    except Exception as exc:
        logger.error(
            "Failed to fetch workflow state for validation report",
            extra={
                "workflow_id": workflow_id,
                "user": user_email,
                "action": "get_validation_report",
                "error": str(exc),
                "error_type": type(exc).__name__,
            },
            exc_info=True,
        )
        return create_error_response(
            request,
            503,
            message="Failed to load validation report.",
            detail="The database may be temporarily unavailable.",
            suggested_action="Please try again in a few moments.",
        )

    # Check if validation report data exists
    if workflow.validation_report is None:
        logger.info(
            "No validation report available yet",
            extra={"workflow_id": workflow_id, "user": user_email, "action": "get_validation_report"},
        )
        return HTMLResponse(
            '<p class="info-text">Validation report not yet available. '
            "The post-deployment validation step may still be in progress.</p>",
            status_code=204,
        )

    # Parse the raw dict into the ValidationReport model
    try:
        report = ValidationReport.model_validate(workflow.validation_report)
    except Exception as exc:
        logger.error(
            "Failed to parse validation report data",
            extra={
                "workflow_id": workflow_id,
                "user": user_email,
                "action": "get_validation_report",
                "error": str(exc),
                "error_type": type(exc).__name__,
            },
            exc_info=True,
        )
        return create_error_response(
            request,
            500,
            message="Failed to load validation report.",
            detail="The report data may be malformed.",
            suggested_action="Contact support if this issue persists.",
        )

    # Group checks by category for the template
    categories = {}
    for check in report.checks:
        categories.setdefault(check.category, []).append(check)

    # Compute summary stats
    pass_count = sum(1 for c in report.checks if c.status == "PASS")
    fail_count = sum(1 for c in report.checks if c.status == "FAIL")

    return templates.TemplateResponse(
        "partials/validation_report.html",
        {
            "request": request,
            "report": report,
            "workflow_id": workflow_id,
            "categories": categories,
            "pass_count": pass_count,
            "fail_count": fail_count,
        },
    )
