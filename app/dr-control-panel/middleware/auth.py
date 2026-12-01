"""Authentication and authorization for the DR Control Panel.

Authentication is delegated to the Application Load Balancer, which performs the
OIDC handshake against Amazon Cognito (``authenticate-cognito`` listener action)
and injects a signed identity JWT into every forwarded request via the
``x-amzn-oidc-data`` header. This module **verifies** that JWT — it validates the
ES256 signature against the regional ELB public-key endpoint, pins the algorithm,
and (when configured) checks the signing ALB ARN — rather than merely trusting
the header's presence.

There are no passwords and no server-side session store in the application:
identity is carried per-request in the verified header, so the service is
stateless and scales horizontally.

For local development without an ALB in front, a fail-closed bypass
(``AUTH_TEST_BYPASS``, default deny) synthesises an identity. It must never be
enabled in a deployed/internet-reachable environment.

Usage:
    from middleware.auth import require_auth, check_app_authorization

    @router.post("/some-protected-route")
    async def protected(user: User = Depends(require_auth)):
        ...
"""

import logging
import re
from typing import Optional

import httpx
import jwt
from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel

from config import get_settings
from services.dynamo_service import DynamoService

logger = logging.getLogger(__name__)

# Header the ALB injects with the signed identity JWT (ES256).
OIDC_DATA_HEADER = "x-amzn-oidc-data"

# ALB identity tokens are signed with ES256 only. Pin it to prevent algorithm
# confusion / "alg=none" downgrade attacks.
_ALLOWED_ALG = "ES256"

# kid is used to build the public-key URL; constrain it to a safe charset so a
# forged header cannot turn key lookup into an SSRF against an arbitrary host.
_KID_RE = re.compile(r"^[A-Za-z0-9\-]{1,128}$")

# Cache of kid -> PEM public key (the regional key set is small and stable).
_public_key_cache: dict[str, str] = {}


# ---------------------------------------------------------------------------
# User model
# ---------------------------------------------------------------------------


class User(BaseModel):
    """Represents an authenticated user in the system."""

    email: str
    name: str
    roles: list[str] = []


# ---------------------------------------------------------------------------
# ALB identity-token verification
# ---------------------------------------------------------------------------


def _elb_public_key_url(region: str, kid: str) -> str:
    """Regional ELB public-key endpoint for an ALB-signed OIDC data token."""
    return f"https://public-keys.auth.elb.{region}.amazonaws.com/{kid}"


async def _get_public_key(region: str, kid: str) -> Optional[str]:
    """Fetch (and cache) the PEM public key for an ALB signing ``kid``."""
    if kid in _public_key_cache:
        return _public_key_cache[kid]
    url = _elb_public_key_url(region, kid)
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            pem = resp.text
    except Exception as exc:  # noqa: BLE001 - any failure must fail closed
        logger.error(
            "Failed to fetch ELB public key",
            extra={"action": "get_public_key", "kid": kid, "error": str(exc)},
        )
        return None
    _public_key_cache[kid] = pem
    return pem


async def _verify_alb_identity(oidc_data: str) -> Optional[User]:
    """Verify an ``x-amzn-oidc-data`` JWT and return the authenticated User.

    Fail-closed: any verification problem returns ``None`` (treated as
    unauthenticated by the callers).
    """
    settings = get_settings()

    # 1. Read the JWT header WITHOUT trusting it, to get kid / alg / signer.
    try:
        header = jwt.get_unverified_header(oidc_data)
    except jwt.InvalidTokenError as exc:
        logger.warning("Malformed OIDC data header", extra={"error": str(exc)})
        return None

    alg = header.get("alg")
    kid = header.get("kid")
    signer = header.get("signer")

    if alg != _ALLOWED_ALG:
        logger.warning("Rejecting OIDC token with unexpected alg", extra={"alg": alg})
        return None
    if not kid or not _KID_RE.match(kid):
        logger.warning("Rejecting OIDC token with invalid kid", extra={"kid": kid})
        return None

    # 2. Defense-in-depth: the token must be signed by OUR ALB when we know its
    #    ARN (the regional key set is shared, so any ALB in-region can produce a
    #    validly-signed token — ingress is SG-restricted to our ALB, and this
    #    closes the gap fully).
    expected_signer = settings.OIDC_EXPECTED_SIGNER
    if expected_signer and signer != expected_signer:
        logger.warning(
            "Rejecting OIDC token from unexpected signer",
            extra={"signer": signer},
        )
        return None

    # 3. Fetch the public key and verify the signature (pinned to ES256).
    pem = await _get_public_key(settings.REGION, kid)
    if pem is None:
        return None
    try:
        claims = jwt.decode(
            oidc_data,
            pem,
            algorithms=[_ALLOWED_ALG],
            options={"verify_aud": False},  # ALB data token carries no aud
        )
    except jwt.InvalidTokenError as exc:
        logger.warning("OIDC token signature/claims invalid", extra={"error": str(exc)})
        return None

    email = claims.get("email")
    if not email:
        logger.warning("OIDC token missing email claim")
        return None

    # Cognito groups -> application roles.
    groups = claims.get("cognito:groups") or []
    if isinstance(groups, str):
        groups = [g for g in groups.split(",") if g]

    return User(
        email=email,
        name=claims.get("name") or claims.get("given_name") or email,
        roles=list(groups),
    )


def _test_bypass_user() -> Optional[User]:
    """Return the synthetic dev user ONLY when AUTH_TEST_BYPASS is enabled."""
    settings = get_settings()
    if not settings.AUTH_TEST_BYPASS:
        return None
    logger.warning(
        "AUTH_TEST_BYPASS is enabled — synthesising a local dev identity. "
        "This must never be set in a deployed environment.",
        extra={"action": "auth_test_bypass"},
    )
    roles = [r.strip() for r in settings.AUTH_TEST_USER_ROLES.split(",") if r.strip()]
    return User(
        email=settings.AUTH_TEST_USER_EMAIL,
        name=settings.AUTH_TEST_USER_NAME,
        roles=roles,
    )


# ---------------------------------------------------------------------------
# FastAPI dependencies
# ---------------------------------------------------------------------------


async def get_current_user(request: Request) -> Optional[User]:
    """Extract and verify the current user from the ALB identity header.

    Does NOT enforce authentication — returns ``None`` when unauthenticated.
    Use :func:`require_auth` where authentication is mandatory.
    """
    oidc_data = request.headers.get(OIDC_DATA_HEADER)
    if oidc_data:
        user = await _verify_alb_identity(oidc_data)
        if user is not None:
            return user
        # A header was present but did not verify — do NOT fall through to the
        # bypass; treat as an attempted spoof and deny.
        return None

    # No ALB identity header (e.g. local dev with no ALB). Fail closed unless the
    # purpose-named bypass is explicitly enabled.
    return _test_bypass_user()


async def require_auth(
    request: Request,
    user: Optional[User] = Depends(get_current_user),
) -> User:
    """Dependency that requires an authenticated user; 401 otherwise.

    Under normal operation the ALB redirects unauthenticated browsers to the
    Cognito hosted UI, so requests reaching the app are already authenticated.
    A request that arrives without a verifiable identity is therefore anomalous
    and is rejected fail-closed with 401 (no app-side login page exists).
    """
    if user is None:
        logger.warning(
            "Unauthenticated access attempt",
            extra={
                "user": "anonymous",
                "action": "require_auth",
                "path": request.url.path,
                "method": request.method,
                "client_ip": request.client.host if request.client else "unknown",
            },
        )
        raise HTTPException(status_code=401, detail="Authentication required")

    return user


# ---------------------------------------------------------------------------
# Authorization helpers
# ---------------------------------------------------------------------------


async def check_app_authorization(user: User, app_id: str) -> bool:
    """Verify a user may act on an application.

    Authorized if the user's email is in the application's ``approval_contacts``.
    Users with the ``admin`` role bypass this check.

    Raises:
        ValueError: If the application is not found (propagated from DynamoService).
    """
    if "admin" in user.roles:
        return True

    dynamo_service = DynamoService()
    application = await dynamo_service.get_application(app_id)

    authorized = user.email in application.approval_contacts

    if not authorized:
        logger.warning(
            "Authorization denied",
            extra={
                "user": user.email,
                "action": "check_app_authorization",
                "app_id": app_id,
                "approval_contacts": application.approval_contacts,
            },
        )

    return authorized


def require_app_authorization(app_id_param: str = "app_id"):
    """Factory for a dependency enforcing application-level authorization.

    Args:
        app_id_param: Name of the path/form parameter carrying the app_id.
    """

    async def _check(request: Request, user: User = Depends(require_auth)) -> None:
        app_id = request.path_params.get(app_id_param)
        if app_id is None:
            form = await request.form()
            app_id = form.get(app_id_param)

        if app_id is None:
            raise HTTPException(
                status_code=400,
                detail="Application ID is required for this operation.",
            )

        try:
            authorized = await check_app_authorization(user, app_id)
        except ValueError:
            raise HTTPException(status_code=404, detail=f"Application not found: {app_id}")

        if not authorized:
            logger.warning(
                "Unauthorized access attempt — returning 403",
                extra={
                    "user": user.email,
                    "user_name": user.name,
                    "user_roles": user.roles,
                    "action": "require_app_authorization",
                    "app_id": app_id,
                    "path": request.url.path,
                    "method": request.method,
                    "client_ip": request.client.host if request.client else "unknown",
                    "event_type": "authorization_denied",
                },
            )
            raise HTTPException(
                status_code=403,
                detail="Access denied. You are not authorized to perform "
                "this action for the specified application.",
            )

    return _check
