"""Error handling service — maps exceptions to user-friendly ErrorResponse instances.

Provides a centralized mapping from HTTP status codes and exception types to
structured ErrorResponse objects. Ensures no stack traces or internal details
leak to the client, and always includes a suggested next action.

Also provides ``create_error_response()`` — a utility function that routers can
call to return the correct response format (HTML fragment for HTMX requests,
JSON for API requests) based on the incoming request headers.
"""

import logging
from pathlib import Path

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse

from models.reports import ErrorResponse

logger = logging.getLogger(__name__)

from template_engine import templates as _templates


# ---------------------------------------------------------------------------
# Default error mappings by HTTP status code
# ---------------------------------------------------------------------------

_DEFAULT_ERRORS: dict[int, ErrorResponse] = {
    400: ErrorResponse(
        error_code="BAD_REQUEST",
        message="The request could not be processed due to invalid input.",
        detail="Please check the form fields and try again.",
        suggested_action="Review your input and resubmit.",
    ),
    403: ErrorResponse(
        error_code="FORBIDDEN",
        message="You do not have permission to perform this action.",
        detail="Your account is not authorized for this operation.",
        suggested_action="Contact your administrator to request access.",
    ),
    404: ErrorResponse(
        error_code="NOT_FOUND",
        message="The requested resource could not be found.",
        detail="The page or item you are looking for does not exist or has been removed.",
        suggested_action="Check the URL or return to the dashboard.",
    ),
    405: ErrorResponse(
        error_code="METHOD_NOT_ALLOWED",
        message="This action is not supported.",
        detail=None,
        suggested_action="Return to the dashboard and try a different action.",
    ),
    408: ErrorResponse(
        error_code="REQUEST_TIMEOUT",
        message="The request took too long to complete.",
        detail="The server did not receive a complete request in time.",
        suggested_action="Try again. If the problem persists, contact support.",
    ),
    409: ErrorResponse(
        error_code="CONFLICT",
        message="This action conflicts with the current state.",
        detail="Another operation may already be in progress.",
        suggested_action="Refresh the page and try again.",
    ),
    422: ErrorResponse(
        error_code="VALIDATION_ERROR",
        message="The submitted data is invalid.",
        detail="One or more fields contain invalid values.",
        suggested_action="Correct the highlighted fields and resubmit.",
    ),
    429: ErrorResponse(
        error_code="RATE_LIMITED",
        message="Too many requests. Please slow down.",
        detail="You have exceeded the allowed request rate.",
        retry_after=30,
        suggested_action="Wait a moment before trying again.",
    ),
    500: ErrorResponse(
        error_code="INTERNAL_ERROR",
        message="An unexpected error occurred.",
        detail="The system encountered a problem processing your request.",
        suggested_action="Try again. If the problem persists, contact support.",
    ),
    502: ErrorResponse(
        error_code="BAD_GATEWAY",
        message="Unable to reach a required service.",
        detail="A downstream service is not responding correctly.",
        suggested_action="Try again in a few moments. The service may be restarting.",
    ),
    503: ErrorResponse(
        error_code="SERVICE_UNAVAILABLE",
        message="The service is temporarily unavailable.",
        detail="The system is experiencing high load or undergoing maintenance.",
        retry_after=10,
        suggested_action="Try again in a few moments.",
    ),
    504: ErrorResponse(
        error_code="GATEWAY_TIMEOUT",
        message="The request timed out waiting for a response.",
        detail="A downstream service took too long to respond.",
        suggested_action="Try again. If this keeps happening, check back later.",
    ),
}


def get_error_response(
    status_code: int,
    *,
    message: str | None = None,
    detail: str | None = None,
    error_code: str | None = None,
    suggested_action: str | None = None,
    retry_after: int | None = None,
) -> ErrorResponse:
    """Build an ErrorResponse for the given HTTP status code.

    Uses sensible defaults from the internal mapping, but allows callers to
    override any field for context-specific messaging.

    Args:
        status_code: The HTTP status code (e.g. 404, 500).
        message: Override the default user-friendly message.
        detail: Override the default detail text.
        error_code: Override the default machine-readable error code.
        suggested_action: Override the default suggested action.
        retry_after: Override the default retry_after value (seconds).

    Returns:
        A fully populated ErrorResponse instance safe for client display.
    """
    default = _DEFAULT_ERRORS.get(status_code)

    if default is None:
        # Fallback for unmapped status codes
        if 400 <= status_code < 500:
            default = _DEFAULT_ERRORS[400]
        else:
            default = _DEFAULT_ERRORS[500]

    return ErrorResponse(
        error_code=error_code or default.error_code,
        message=message or default.message,
        detail=detail if detail is not None else default.detail,
        retry_after=retry_after if retry_after is not None else default.retry_after,
        suggested_action=suggested_action or default.suggested_action,
    )


# ---------------------------------------------------------------------------
# Workflow-specific error helpers
# ---------------------------------------------------------------------------


def workflow_not_found_error(workflow_id: str) -> ErrorResponse:
    """Error response for a workflow that cannot be found."""
    return ErrorResponse(
        error_code="WORKFLOW_NOT_FOUND",
        message="Workflow not found.",
        detail=f"No workflow exists with the given identifier.",
        suggested_action="Check the workflow ID or return to the dashboard.",
    )


def application_not_found_error(app_id: str) -> ErrorResponse:
    """Error response for an application that cannot be found."""
    return ErrorResponse(
        error_code="APPLICATION_NOT_FOUND",
        message="Application not found.",
        detail="The selected application does not exist in the registry.",
        suggested_action="Select a different application from the dropdown.",
    )


def unauthorized_error() -> ErrorResponse:
    """Error response for unauthorized access attempts."""
    return ErrorResponse(
        error_code="UNAUTHORIZED",
        message="You are not authorized to perform this action.",
        detail="Your account is not listed as an approval contact for this application.",
        suggested_action="Contact your administrator to request access.",
    )


def agent_unavailable_error() -> ErrorResponse:
    """Error response when the Coordination Agent cannot be reached."""
    return ErrorResponse(
        error_code="AGENT_UNAVAILABLE",
        message="The orchestration service is temporarily unavailable.",
        detail="The Coordination Agent could not be reached.",
        retry_after=30,
        suggested_action="Try again in a few moments. The service may be restarting.",
    )


def database_unavailable_error() -> ErrorResponse:
    """Error response when DynamoDB operations fail."""
    return ErrorResponse(
        error_code="DATABASE_UNAVAILABLE",
        message="The database is temporarily unavailable.",
        detail="Unable to read or write workflow data at this time.",
        retry_after=10,
        suggested_action="Try again in a few moments.",
    )


# ---------------------------------------------------------------------------
# Response utility — returns HTML or JSON based on request type
# ---------------------------------------------------------------------------


def _is_htmx_request(request: Request) -> bool:
    """Check if the request was made by HTMX (expects HTML fragment)."""
    return request.headers.get("HX-Request") == "true"


def _is_json_request(request: Request) -> bool:
    """Check if the request expects a JSON response (API client)."""
    accept = request.headers.get("Accept", "")
    return "application/json" in accept


def create_error_response(
    request: Request,
    status_code: int,
    *,
    message: str | None = None,
    detail: str | None = None,
    error_code: str | None = None,
    suggested_action: str | None = None,
    retry_after: int | None = None,
) -> HTMLResponse | JSONResponse:
    """Create a formatted error response appropriate for the request type.

    This is the primary utility that routers should use to return consistent,
    user-friendly error responses. It:
    - Builds an ErrorResponse with sensible defaults (no stack traces)
    - Returns an HTML error fragment for HTMX requests
    - Returns a JSON error body for API/JSON requests
    - Always includes a suggested action for the user
    - Logs the error with structured context for CloudWatch

    Args:
        request: The incoming FastAPI request (used to detect HTMX vs JSON).
        status_code: HTTP status code (e.g. 404, 500, 503).
        message: Override the default user-friendly message.
        detail: Override the default detail text. Never pass raw stack traces.
        error_code: Override the default machine-readable error code.
        suggested_action: Override the default suggested action.
        retry_after: Seconds before the client should retry (for 503/429).

    Returns:
        HTMLResponse (error fragment) for HTMX requests, or
        JSONResponse (structured ErrorResponse) for API requests.

    Example usage in a router::

        from services.error_service import create_error_response

        @router.get("/items/{item_id}")
        async def get_item(request: Request, item_id: str):
            try:
                item = await service.get(item_id)
            except ValueError:
                return create_error_response(
                    request, 404,
                    message="Item not found.",
                    suggested_action="Check the item ID or return to the list.",
                )
    """
    error = get_error_response(
        status_code,
        message=message,
        detail=detail,
        error_code=error_code,
        suggested_action=suggested_action,
        retry_after=retry_after,
    )

    # Log the error response with structured context for CloudWatch
    log_level = logging.WARNING if status_code < 500 else logging.ERROR
    logger.log(
        log_level,
        "Error response returned",
        extra={
            "action": "error_response",
            "status_code": status_code,
            "error_code": error.error_code,
            "error_message": error.message,
            "path": request.url.path,
            "method": request.method,
            "client_ip": request.client.host if request.client else "unknown",
        },
    )

    # JSON response for API clients
    if _is_json_request(request) and not _is_htmx_request(request):
        headers = {}
        if error.retry_after:
            headers["Retry-After"] = str(error.retry_after)
        return JSONResponse(
            status_code=status_code,
            content=error.model_dump(exclude_none=True),
            headers=headers or None,
        )

    # HTML response
    headers = {}
    if error.retry_after:
        headers["Retry-After"] = str(error.retry_after)

    if _is_htmx_request(request):
        # HTMX partial — return just the error fragment
        html_content = _templates.get_template("partials/error_fragment.html").render(
            request=request,
            error=error,
            status_code=status_code,
        )
    else:
        # Full-page browser navigation — render within base layout
        html_content = _templates.get_template("pages/error.html").render(
            request=request,
            error=error,
            status_code=status_code,
        )

    return HTMLResponse(
        content=html_content,
        status_code=status_code,
        headers=headers or None,
    )


def create_error_response_from_model(
    request: Request,
    status_code: int,
    error: ErrorResponse,
) -> HTMLResponse | JSONResponse:
    """Create a formatted error response from a pre-built ErrorResponse model.

    Use this when you already have an ErrorResponse instance (e.g. from one of
    the domain-specific helpers like ``workflow_not_found_error()``).

    Args:
        request: The incoming FastAPI request.
        status_code: HTTP status code.
        error: A pre-built ErrorResponse instance.

    Returns:
        HTMLResponse or JSONResponse depending on request type.
    """
    if _is_json_request(request) and not _is_htmx_request(request):
        headers = {}
        if error.retry_after:
            headers["Retry-After"] = str(error.retry_after)
        return JSONResponse(
            status_code=status_code,
            content=error.model_dump(exclude_none=True),
            headers=headers or None,
        )

    headers = {}
    if error.retry_after:
        headers["Retry-After"] = str(error.retry_after)

    if _is_htmx_request(request):
        html_content = _templates.get_template("partials/error_fragment.html").render(
            request=request,
            error=error,
            status_code=status_code,
        )
    else:
        html_content = _templates.get_template("pages/error.html").render(
            request=request,
            error=error,
            status_code=status_code,
        )

    return HTMLResponse(
        content=html_content,
        status_code=status_code,
        headers=headers or None,
    )
