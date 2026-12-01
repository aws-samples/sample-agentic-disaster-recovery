"""Auth router — logout endpoint for the DR Control Panel.

Login is handled entirely by the ALB + Cognito hosted UI (the
``authenticate-cognito`` listener action); there is no application login form and
no password handling in the app. This router provides only logout, which expires
the ALB session cookies and redirects to the Cognito hosted-UI logout endpoint so
the next visit re-authenticates.
"""

import logging

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from config import get_settings

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])

# The ALB stores its authentication session in one or more cookies named with
# this prefix (it sometimes shards across AWSELBAuthSessionCookie-0/-1).
_ALB_COOKIE_PREFIX = "AWSELBAuthSessionCookie"


@router.get("/logout")
async def logout(request: Request):
    """Log the user out.

    Expires the ALB auth session cookies and redirects to the Cognito hosted-UI
    logout URL (when configured), otherwise to the home page. Clearing the ALB
    cookies forces the ALB to re-run the Cognito authentication flow on the next
    request.
    """
    settings = get_settings()
    target = settings.COGNITO_LOGOUT_URL or "/"

    response = RedirectResponse(url=target, status_code=303)
    for name in request.cookies:
        if name.startswith(_ALB_COOKIE_PREFIX):
            response.delete_cookie(key=name)

    logger.info(
        "User logged out",
        extra={
            "action": "logout",
            "client_ip": request.client.host if request.client else "unknown",
        },
    )
    return response
