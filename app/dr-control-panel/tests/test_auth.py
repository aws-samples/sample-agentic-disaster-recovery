"""Tests for ALB + Cognito OIDC identity verification (middleware/auth.py).

The ALB injects a signed `x-amzn-oidc-data` JWT (ES256). The app must VERIFY it
(signature, pinned algorithm, optional signer) rather than merely detect the
header. These tests exercise that verification with an in-test EC key pair, so
no network call to the ELB public-key endpoint is made.
"""

import importlib

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from starlette.requests import Request

import config
import middleware.auth as auth


# ---------------------------------------------------------------------------
# Key material + helpers
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def ec_keys():
    """An EC P-256 key pair (private PEM for signing, public PEM for verify)."""
    private_key = ec.generate_private_key(ec.SECP256R1())
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    return private_pem, public_pem


_KID = "test-kid-0001"
_SIGNER = "arn:aws:elasticloadbalancing:eu-central-1:111122223333:loadbalancer/app/dr-cp/abc123"


def _make_token(private_pem: str, claims: dict, *, alg: str = "ES256", kid: str = _KID, signer: str = _SIGNER) -> str:
    headers = {"kid": kid, "signer": signer}
    key = private_pem if alg != "HS256" else "symmetric-secret"
    return jwt.encode(claims, key, algorithm=alg, headers=headers)


def _claims(**over):
    base = {"email": "op@example.com", "name": "Op", "cognito:groups": ["operator"]}
    base.update(over)
    return base


def _request(headers: dict) -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "query_string": b"",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": ("203.0.113.5", 12345),
    }
    return Request(scope)


@pytest.fixture(autouse=True)
def _reset(monkeypatch, ec_keys):
    """Reset settings + key cache; stub the public-key fetch to the test key."""
    _priv, pub = ec_keys
    config.get_settings.cache_clear()
    auth._public_key_cache.clear()
    # Default settings for most tests: expected signer set, bypass off.
    monkeypatch.setenv("OIDC_EXPECTED_SIGNER", _SIGNER)
    monkeypatch.setenv("AUTH_TEST_BYPASS", "false")
    config.get_settings.cache_clear()

    async def _fake_get_key(region: str, kid: str) -> str:
        return pub

    monkeypatch.setattr(auth, "_get_public_key", _fake_get_key)
    yield
    config.get_settings.cache_clear()
    auth._public_key_cache.clear()


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------


async def test_valid_token_returns_user(ec_keys):
    priv, _ = ec_keys
    token = _make_token(priv, _claims(**{"cognito:groups": ["admin", "operator"]}))
    user = await auth._verify_alb_identity(token)
    assert user is not None
    assert user.email == "op@example.com"
    assert user.roles == ["admin", "operator"]


async def test_groups_as_comma_string(ec_keys):
    priv, _ = ec_keys
    token = _make_token(priv, _claims(**{"cognito:groups": "operator,viewer"}))
    user = await auth._verify_alb_identity(token)
    assert user.roles == ["operator", "viewer"]


async def test_hs256_algorithm_rejected(ec_keys):
    """Algorithm confusion: a non-ES256 token must be rejected even if 'valid'."""
    priv, _ = ec_keys
    token = _make_token(priv, _claims(), alg="HS256")
    assert await auth._verify_alb_identity(token) is None


async def test_tampered_signature_rejected(ec_keys):
    priv, _ = ec_keys
    token = _make_token(priv, _claims())
    tampered = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
    assert await auth._verify_alb_identity(tampered) is None


async def test_signer_mismatch_rejected(ec_keys):
    priv, _ = ec_keys
    token = _make_token(priv, _claims(), signer="arn:aws:elasticloadbalancing:eu-central-1:999:loadbalancer/app/evil/x")
    assert await auth._verify_alb_identity(token) is None


async def test_invalid_kid_rejected_without_network(ec_keys, monkeypatch):
    """A kid outside the safe charset must be rejected before any key lookup."""
    priv, _ = ec_keys

    async def _boom(region, kid):  # pragma: no cover - must not be called
        raise AssertionError("public key lookup attempted for unsafe kid")

    monkeypatch.setattr(auth, "_get_public_key", _boom)
    token = _make_token(priv, _claims(), kid="../../evil/host")
    assert await auth._verify_alb_identity(token) is None


async def test_missing_email_rejected(ec_keys):
    priv, _ = ec_keys
    token = _make_token(priv, {"name": "No Email", "cognito:groups": []})
    assert await auth._verify_alb_identity(token) is None


# ---------------------------------------------------------------------------
# get_current_user / require_auth (fail-closed + bypass)
# ---------------------------------------------------------------------------


async def test_get_current_user_valid_header(ec_keys):
    priv, _ = ec_keys
    token = _make_token(priv, _claims())
    user = await auth.get_current_user(_request({auth.OIDC_DATA_HEADER: token}))
    assert user is not None and user.email == "op@example.com"


async def test_present_but_invalid_header_does_not_fall_back_to_bypass(ec_keys, monkeypatch):
    """A present-but-unverifiable header is a spoof attempt: deny, never bypass."""
    priv, _ = ec_keys
    monkeypatch.setenv("AUTH_TEST_BYPASS", "true")
    config.get_settings.cache_clear()
    bad = _make_token(priv, _claims(), alg="HS256")
    assert await auth.get_current_user(_request({auth.OIDC_DATA_HEADER: bad})) is None


async def test_no_header_fails_closed_by_default():
    assert await auth.get_current_user(_request({})) is None


async def test_no_header_bypass_enabled_returns_dev_user(monkeypatch):
    monkeypatch.setenv("AUTH_TEST_BYPASS", "true")
    monkeypatch.setenv("AUTH_TEST_USER_EMAIL", "dev@example.com")
    monkeypatch.setenv("AUTH_TEST_USER_ROLES", "admin,operator")
    config.get_settings.cache_clear()
    user = await auth.get_current_user(_request({}))
    assert user is not None
    assert user.email == "dev@example.com"
    assert user.roles == ["admin", "operator"]


async def test_require_auth_raises_401_when_unauthenticated():
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        await auth.require_auth(_request({}), user=None)
    assert exc.value.status_code == 401
