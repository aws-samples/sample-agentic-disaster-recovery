"""DR Control Panel — FastAPI application entry point.

Provides the web UI for managing disaster recovery failover/failback workflows.
Uses Jinja2 for server-side rendering with HTMX for dynamic updates.
"""

import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import HTTPException
from fastapi.staticfiles import StaticFiles
from pythonjsonlogger import jsonlogger

from config import get_settings
from routers.approvals import router as approvals_router
from routers.auth import router as auth_router
from routers.dashboard import router as dashboard_router
from routers.history import router as history_router
from routers.reports import router as reports_router
from routers.sse import router as sse_router
from routers.traces import router as traces_router
from routers.onboarding import router as onboarding_router
from routers.workflows import router as workflows_router

# ---------------------------------------------------------------------------
# Structured logging configuration
# ---------------------------------------------------------------------------

settings = get_settings()


def _configure_logging() -> None:
    """Configure structured JSON logging to stdout for CloudWatch ingestion.

    Uses python-json-logger to emit all log records as JSON objects. Every
    field passed via the ``extra`` dict (e.g. workflow_id, user, action) is
    automatically included in the JSON output alongside standard fields.
    """
    handler = logging.StreamHandler(sys.stdout)
    formatter = jsonlogger.JsonFormatter(
        fmt="%(asctime)s %(levelname)s %(name)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
        rename_fields={
            "asctime": "timestamp",
            "levelname": "level",
            "name": "logger",
        },
    )
    handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
    root_logger.setLevel(getattr(logging, settings.LOG_LEVEL))

    # Suppress noisy third-party loggers
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("botocore").setLevel(logging.WARNING)


_configure_logging()
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Path setup
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"

# ---------------------------------------------------------------------------
# Application lifespan
# ---------------------------------------------------------------------------


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application startup and shutdown lifecycle."""
    logger.info("DR Control Panel starting up (version=%s)", settings.APP_VERSION)
    yield
    logger.info("DR Control Panel shutting down")


# ---------------------------------------------------------------------------
# FastAPI application
# ---------------------------------------------------------------------------

app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    description="DR Control Panel UI for managing disaster recovery workflows",
    lifespan=lifespan,
)

# CSRF protection middleware
from middleware.csrf import CSRFMiddleware

app.add_middleware(CSRFMiddleware)

# Jinja2 template engine (shared instance with cache disabled for Python 3.14 compat)
from template_engine import templates

# Static file serving (CSS, JS, images)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# ---------------------------------------------------------------------------
# Router registration
# ---------------------------------------------------------------------------

app.include_router(auth_router)
app.include_router(approvals_router)
app.include_router(dashboard_router)
app.include_router(history_router)
app.include_router(onboarding_router)
app.include_router(reports_router)
app.include_router(sse_router)
app.include_router(traces_router)
app.include_router(workflows_router)

# ---------------------------------------------------------------------------
# Health check endpoint
# ---------------------------------------------------------------------------


@app.get("/health", tags=["health"])
async def health_check() -> dict:
    """Health check endpoint for load balancer and container orchestration."""
    return {"status": "healthy"}


# ---------------------------------------------------------------------------
# Global exception handlers
# ---------------------------------------------------------------------------

from services.error_service import create_error_response


def _get_user_identity(request: Request) -> str:
    """Best-effort user identity for structured error logging only.

    Full identity verification happens in the auth dependency; here we just read
    the Cognito subject the ALB injects, so error logs carry a principal without
    re-verifying on every error path.
    """
    return request.headers.get("x-amzn-oidc-identity") or "anonymous"


@app.exception_handler(403)
async def forbidden_exception_handler(request: Request, exc: HTTPException):
    """Handle 403 Forbidden responses with a user-friendly message and CloudWatch logging.

    Logs the unauthorized access attempt with the user's identity (extracted from
    session cookie) so that security events are visible in CloudWatch structured logs.
    """

    # Extract user identity for logging
    user_identity = _get_user_identity(request)

    logger.warning(
        "Access denied (403)",
        extra={
            "user": user_identity,
            "action": "access_denied",
            "path": request.url.path,
            "method": request.method,
            "detail": getattr(exc, "detail", "Access denied"),
            "client_ip": request.client.host if request.client else "unknown",
        },
    )

    detail_message = getattr(exc, "detail", None) or (
        "You are not authorized to perform this action."
    )

    return create_error_response(
        request,
        403,
        message="Access denied.",
        detail=detail_message,
        suggested_action="Contact your administrator to request access.",
    )


@app.exception_handler(404)
async def not_found_exception_handler(request: Request, exc: HTTPException):
    """Handle 404 Not Found responses with a user-friendly message."""
    detail_message = getattr(exc, "detail", None) or (
        "The page or resource you are looking for does not exist."
    )

    user_identity = _get_user_identity(request)

    logger.info(
        "Resource not found (404)",
        extra={
            "user": user_identity,
            "action": "resource_not_found",
            "path": request.url.path,
            "method": request.method,
            "detail": detail_message,
        },
    )

    return create_error_response(
        request,
        404,
        detail=detail_message,
    )


@app.exception_handler(500)
async def internal_error_handler(request: Request, exc: HTTPException):
    """Handle 500 Internal Server Error with a safe, user-friendly message."""
    user_identity = _get_user_identity(request)

    logger.error(
        "Internal server error (500)",
        extra={
            "user": user_identity,
            "action": "internal_error",
            "path": request.url.path,
            "method": request.method,
        },
    )

    return create_error_response(request, 500)


@app.exception_handler(502)
async def bad_gateway_handler(request: Request, exc: HTTPException):
    """Handle 502 Bad Gateway — downstream service unreachable."""
    user_identity = _get_user_identity(request)

    logger.error(
        "Bad gateway (502)",
        extra={
            "user": user_identity,
            "action": "bad_gateway",
            "path": request.url.path,
            "method": request.method,
        },
    )

    return create_error_response(request, 502)


@app.exception_handler(503)
async def service_unavailable_handler(request: Request, exc: HTTPException):
    """Handle 503 Service Unavailable — system overloaded or in maintenance."""
    user_identity = _get_user_identity(request)

    logger.warning(
        "Service unavailable (503)",
        extra={
            "user": user_identity,
            "action": "service_unavailable",
            "path": request.url.path,
            "method": request.method,
        },
    )

    return create_error_response(request, 503)


@app.exception_handler(504)
async def gateway_timeout_handler(request: Request, exc: HTTPException):
    """Handle 504 Gateway Timeout — downstream service too slow."""
    user_identity = _get_user_identity(request)

    logger.error(
        "Gateway timeout (504)",
        extra={
            "user": user_identity,
            "action": "gateway_timeout",
            "path": request.url.path,
            "method": request.method,
        },
    )

    return create_error_response(request, 504)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """Catch-all handler to prevent stack traces from leaking to clients.

    Logs the full exception with traceback to CloudWatch but returns only
    a safe, user-friendly ErrorResponse to the client.
    """
    user_identity = _get_user_identity(request)

    logger.error(
        "Unhandled exception",
        extra={
            "user": user_identity,
            "action": "unhandled_exception",
            "path": request.url.path,
            "method": request.method,
            "exception_type": type(exc).__name__,
            "exception_message": str(exc),
        },
        exc_info=True,
    )

    return create_error_response(
        request,
        500,
        message="An unexpected error occurred.",
        detail="The system encountered a problem processing your request.",
        suggested_action="Try again. If the problem persists, contact support.",
    )
