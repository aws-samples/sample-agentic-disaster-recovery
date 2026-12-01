"""Environment configuration for the DR Control Panel.

All settings are loaded from environment variables with sensible defaults
for local development. Use a .env file or container environment for deployment.
"""

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    # DynamoDB table names — coordinator three-table schema
    EXECUTIONS_TABLE_NAME: str = "agenticdr-dr-executions"
    TASKS_TABLE_NAME: str = "agenticdr-dr-tasks"
    APPROVALS_TABLE_NAME: str = "agenticdr-dr-approvals"
    REGISTRY_TABLE_NAME: str = "dr-application-registry"

    # S3 plans bucket (MRDR workbooks — set by Terraform at deploy time)
    PLANS_BUCKET: str = ""

    # Agent runtime (Coordination Agent Bedrock AgentCore Runtime ARN)
    AGENT_RUNTIME_ARN: str = ""

    # Agent observability endpoint (for traces)
    AGENT_ENDPOINT: str = "http://localhost:8080"

    # AWS region
    REGION: str = "eu-central-1"

    # Logging
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    # Application settings
    APP_NAME: str = "dr-control-panel"
    APP_VERSION: str = "0.1.0"

    # SSE polling interval (seconds)
    SSE_POLL_INTERVAL: int = 2

    # Request timeout (seconds)
    REQUEST_TIMEOUT: int = 30

    # Circuit breaker settings
    CIRCUIT_BREAKER_FAILURE_THRESHOLD: int = 3
    CIRCUIT_BREAKER_WINDOW_SECONDS: int = 60
    CIRCUIT_BREAKER_RECOVERY_SECONDS: int = 30

    # --- Authentication (ALB + Cognito OIDC) ---------------------------------
    # The ALB authenticates against Cognito and injects a signed identity JWT in
    # the `x-amzn-oidc-data` header. The app verifies that JWT's ES256 signature
    # against the regional ELB public-key endpoint. No passwords live in the app.

    # When set, the verified JWT's `signer` header MUST equal this ALB ARN
    # (defense-in-depth: rejects validly-signed tokens minted by any other ALB in
    # the region). Injected by Terraform from the control panel ALB ARN.
    OIDC_EXPECTED_SIGNER: str = ""

    # Cognito hosted-UI logout URL; /auth/logout redirects here after clearing the
    # ALB session cookies. Injected by Terraform when the UI is deployed.
    COGNITO_LOGOUT_URL: str = ""

    # Fail-closed local/test bypass. Defaults to DENY. Only when explicitly set
    # true (e.g. local dev with no ALB in front) does the app synthesise an
    # identity instead of requiring a verified ALB header. Never enable in a
    # deployed/internet-reachable environment.
    AUTH_TEST_BYPASS: bool = False
    AUTH_TEST_USER_EMAIL: str = "dev@example.com"
    AUTH_TEST_USER_NAME: str = "Local Dev"
    AUTH_TEST_USER_ROLES: str = "admin,operator"  # comma-separated

    model_config = {
        "env_prefix": "",
        "case_sensitive": True,
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "extra": "ignore",
    }


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings.

    Uses lru_cache so the settings are only loaded once per process.
    Call get_settings.cache_clear() in tests to reset.
    """
    return Settings()
