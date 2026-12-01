"""Retry utility for DynamoDB write operations with exponential backoff.

Provides a helper to retry transient errors while immediately re-raising
known non-retryable errors (e.g., DuplicateApplicationError).
"""

import asyncio
import logging

from models.onboarding import DuplicateApplicationError
from models.registry import AppRegistryEntry
from services.dynamo_service import DynamoService

logger = logging.getLogger(__name__)


async def create_application_with_retry(
    dynamo_service: DynamoService,
    entry: AppRegistryEntry,
    max_retries: int = 3,
) -> None:
    """Create application in DynamoDB with retry on transient failures.

    Retries up to max_retries times with exponential backoff (1s, 2s, 4s).
    Does NOT retry on DuplicateApplicationError (re-raises immediately).

    Args:
        dynamo_service: The DynamoService instance to use.
        entry: The application registry entry to create.
        max_retries: Maximum number of retry attempts.

    Raises:
        DuplicateApplicationError: If app_id already exists (not retried).
        Exception: Final error after all retries exhausted.
    """
    for attempt in range(max_retries):
        try:
            await dynamo_service.create_application(entry)
            return
        except DuplicateApplicationError:
            raise  # Don't retry duplicates
        except Exception:
            if attempt == max_retries - 1:
                raise
            delay = 2**attempt  # 1s, 2s, 4s
            logger.warning(
                "Transient error creating application, retrying",
                extra={
                    "app_id": entry.app_id,
                    "attempt": attempt + 1,
                    "max_retries": max_retries,
                    "next_delay_s": delay,
                },
            )
            await asyncio.sleep(delay)
