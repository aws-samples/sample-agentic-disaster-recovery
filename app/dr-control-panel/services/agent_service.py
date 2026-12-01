"""Agent service for invoking the Coordination Agent.

Uses the boto3 bedrock-agentcore client to invoke the coordinator's
AgentCore Runtime via its ARN. Includes circuit breaker pattern for
resilience and structured logging.
"""

import json
import logging
import time
from enum import Enum
from typing import Optional

import boto3
from botocore.exceptions import ClientError

from config import get_settings

logger = logging.getLogger(__name__)


class CircuitState(str, Enum):
    """Circuit breaker states."""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    """Self-contained circuit breaker implementation.

    Tracks failures within a rolling time window. When the failure
    threshold is reached, the circuit opens and rejects calls immediately.
    After a recovery period, one test request is allowed through (half-open).
    """

    def __init__(
        self,
        failure_threshold: int = 3,
        window_seconds: int = 60,
        recovery_seconds: int = 30,
    ) -> None:
        self._failure_threshold = failure_threshold
        self._window_seconds = window_seconds
        self._recovery_seconds = recovery_seconds
        self._state = CircuitState.CLOSED
        self._failures: list[float] = []
        self._opened_at: Optional[float] = None

    @property
    def state(self) -> CircuitState:
        if self._state == CircuitState.OPEN:
            if self._opened_at and (
                time.monotonic() - self._opened_at >= self._recovery_seconds
            ):
                return CircuitState.HALF_OPEN
        return self._state

    def allow_request(self) -> bool:
        current_state = self.state
        if current_state == CircuitState.CLOSED:
            return True
        if current_state == CircuitState.HALF_OPEN:
            return True
        return False

    def record_success(self) -> None:
        previous_state = self.state
        if previous_state == CircuitState.HALF_OPEN:
            self._state = CircuitState.CLOSED
            self._failures.clear()
            self._opened_at = None
        elif previous_state == CircuitState.CLOSED:
            self._prune_old_failures()

    def record_failure(self) -> None:
        now = time.monotonic()
        previous_state = self.state

        if previous_state == CircuitState.HALF_OPEN:
            self._state = CircuitState.OPEN
            self._opened_at = now
            self._failures.clear()
            return

        self._failures.append(now)
        self._prune_old_failures()

        if len(self._failures) >= self._failure_threshold:
            self._state = CircuitState.OPEN
            self._opened_at = now

    def _prune_old_failures(self) -> None:
        cutoff = time.monotonic() - self._window_seconds
        self._failures = [t for t in self._failures if t > cutoff]


class AgentService:
    """Invokes the Coordination Agent via Bedrock AgentCore Runtime.

    Uses boto3's bedrock-agentcore client to call invoke_agent_runtime
    with the coordinator's ARN. The coordinator is responsible for
    orchestrating the multi-agent workflow.
    """

    def __init__(self) -> None:
        settings = get_settings()
        self._runtime_arn = settings.AGENT_RUNTIME_ARN
        self._region = settings.REGION
        self._timeout = settings.REQUEST_TIMEOUT
        self.circuit_breaker = CircuitBreaker(
            failure_threshold=settings.CIRCUIT_BREAKER_FAILURE_THRESHOLD,
            window_seconds=settings.CIRCUIT_BREAKER_WINDOW_SECONDS,
            recovery_seconds=settings.CIRCUIT_BREAKER_RECOVERY_SECONDS,
        )

    async def trigger_workflow(
        self,
        app_id: str,
        workflow_type: str,
        target_region: str,
        workflow_id: str,
        triggered_by: str,
        scenario: str = "dr_event",
    ) -> None:
        """Invoke the Coordination Agent to start a DR workflow.

        Sends a minimal start_dr payload to the AgentCore Runtime via boto3.
        The coordinator enriches the application metadata from the registry
        table (by ``app_id``) and derives the MRDR plan S3 URI by convention,
        then begins executing the workflow and writing state to DynamoDB.

        Raises:
            AgentInvocationError: If the runtime invocation fails.
            CircuitBreakerOpenError: If the circuit breaker is open.
        """
        if not self.circuit_breaker.allow_request():
            logger.warning(
                "Circuit breaker open: rejecting agent invocation",
                extra={"workflow_id": workflow_id, "app_id": app_id},
            )
            raise CircuitBreakerOpenError(
                "Agent service is temporarily unavailable (circuit breaker open). "
                "Please retry in 30 seconds."
            )

        # Build minimal coordinator start_dr payload. The coordinator enriches
        # the full app_registry from DynamoDB and computes plan_s3_uri from app_id.
        payload = {
            "command": "start_dr",
            "execution_id": workflow_id,
            "app_id": app_id,
            "scenario": scenario,
            "target_region": target_region,
            "flags": {},
        }

        logger.info(
            "Invoking Coordination Agent Runtime",
            extra={
                "workflow_id": workflow_id,
                "app_id": app_id,
                "scenario": scenario,
                "runtime_arn": self._runtime_arn,
            },
        )

        try:
            # Use boto3 bedrock-agentcore client (sync — run in thread for async compat)
            import asyncio
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(None, self._invoke_runtime, payload, workflow_id)

        except AgentInvocationError:
            raise
        except CircuitBreakerOpenError:
            raise
        except Exception as e:
            self.circuit_breaker.record_failure()
            logger.error(
                "Unexpected error invoking agent",
                extra={
                    "workflow_id": workflow_id,
                    "app_id": app_id,
                    "error": str(e),
                    "error_type": type(e).__name__,
                },
            )
            raise AgentInvocationError(f"Unexpected error: {str(e)}") from e

        self.circuit_breaker.record_success()
        logger.info(
            "Coordination Agent invoked successfully",
            extra={"workflow_id": workflow_id, "app_id": app_id},
        )

    def _invoke_runtime(self, payload: dict, workflow_id: str) -> None:
        """Synchronous boto3 call to invoke_agent_runtime."""
        try:
            client = boto3.client("bedrock-agentcore", region_name=self._region)
            response = client.invoke_agent_runtime(
                agentRuntimeArn=self._runtime_arn,
                payload=json.dumps(payload).encode(),
            )
            # We don't need to consume the stream here — the coordinator
            # writes state to DynamoDB and the UI polls it via SSE.
            # Just confirm the invocation was accepted.
            logger.info(
                "Agent runtime invocation accepted",
                extra={"workflow_id": workflow_id, "response_keys": list(response.keys())},
            )
        except ClientError as e:
            error_code = e.response.get("Error", {}).get("Code", "")
            error_msg = e.response.get("Error", {}).get("Message", str(e))

            if error_code in ("ThrottlingException", "ServiceUnavailableException"):
                self.circuit_breaker.record_failure()

            logger.error(
                "Agent runtime invocation failed",
                extra={
                    "workflow_id": workflow_id,
                    "error_code": error_code,
                    "error_message": error_msg,
                },
            )
            raise AgentInvocationError(
                f"Runtime invocation failed ({error_code}): {error_msg}"
            ) from e
        except Exception as e:
            self.circuit_breaker.record_failure()
            raise AgentInvocationError(f"Cannot invoke runtime: {str(e)}") from e


class AgentInvocationError(Exception):
    """Raised when the Coordination Agent invocation fails."""
    pass


class CircuitBreakerOpenError(Exception):
    """Raised when the circuit breaker is open and rejecting requests."""
    pass
