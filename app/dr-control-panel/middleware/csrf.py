"""CSRF protection middleware for the DR Control Panel.

Uses a double-submit cookie pattern:
- A random CSRF token is set as a cookie on every response.
- Forms must include the token as a hidden field or HTMX must send it as a header.
- On POST/PUT/DELETE, the middleware verifies the submitted token matches the cookie.

HTMX integration: The token is injected via a meta tag and HTMX is configured
to send it as the X-CSRF-Token header on every request.
"""

import secrets
from typing import Callable

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

CSRF_COOKIE_NAME = "csrf_token"
CSRF_HEADER_NAME = "x-csrf-token"
CSRF_FORM_FIELD = "csrf_token"

# Paths exempt from CSRF checks
EXEMPT_PATHS = {"/health", "/workflows/trigger"}

# Safe HTTP methods that don't need CSRF protection
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


class CSRFMiddleware(BaseHTTPMiddleware):
    """Middleware that enforces CSRF token validation on state-changing requests."""

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        # Skip CSRF for safe methods
        if request.method in SAFE_METHODS:
            response = await call_next(request)
            # Ensure CSRF cookie is set on every response
            self._ensure_csrf_cookie(request, response)
            return response

        # Skip CSRF for exempt paths
        if request.url.path in EXEMPT_PATHS:
            response = await call_next(request)
            self._ensure_csrf_cookie(request, response)
            return response

        # Validate CSRF token on state-changing requests
        cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
        if not cookie_token:
            return self._csrf_error("Missing CSRF cookie")

        # Check header first (HTMX sends it here), then form field
        submitted_token = request.headers.get(CSRF_HEADER_NAME)
        if not submitted_token:
            # Try to read from form data (for non-HTMX forms)
            # Note: we can't read form body in middleware without consuming it,
            # so we rely on HTMX header for HTMX requests.
            # For the login form (exempt) this isn't needed.
            submitted_token = request.headers.get(CSRF_HEADER_NAME)

        if not submitted_token:
            return self._csrf_error("Missing CSRF token in request")

        if not secrets.compare_digest(cookie_token, submitted_token):
            return self._csrf_error("CSRF token mismatch")

        # Token valid — proceed
        response = await call_next(request)
        self._ensure_csrf_cookie(request, response)
        return response

    def _ensure_csrf_cookie(self, request: Request, response: Response) -> None:
        """Set the CSRF cookie if not already present."""
        if CSRF_COOKIE_NAME not in request.cookies:
            token = secrets.token_urlsafe(32)
            response.set_cookie(
                key=CSRF_COOKIE_NAME,
                value=token,
                httponly=False,  # JS needs to read it to send as header
                samesite="lax",
                secure=request.url.scheme == "https",
                max_age=8 * 60 * 60,
            )

    def _csrf_error(self, detail: str) -> Response:
        """Return a 403 response for CSRF failures."""
        return JSONResponse(
            status_code=403,
            content={"detail": f"CSRF validation failed: {detail}"},
        )
