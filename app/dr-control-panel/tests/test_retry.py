"""Tests for create_application_with_retry utility."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from models.onboarding import DuplicateApplicationError
from models.registry import AppRegistryEntry
from services.retry import create_application_with_retry


def _make_entry(app_id: str = "retry-test-app") -> AppRegistryEntry:
    """Create a valid AppRegistryEntry for testing."""
    return AppRegistryEntry(
        app_id=app_id,
        business_unit="engineering",
        tf_organization="acme-corp",
        tf_workspace="my-workspace",
        primary_region="us-east-1",
        dr_region="us-west-2",
        rpo_hours=4.0,
        approval_contacts=["owner@example.com"],
        current_state="primary_active",
    )


@pytest.fixture
def mock_sleep():
    """Patch asyncio.sleep in the retry module to avoid real delays."""
    with patch("services.retry.asyncio.sleep", new=AsyncMock()) as mocked:
        yield mocked


class TestCreateApplicationWithRetry:
    """Tests for the retry wrapper around DynamoService.create_application."""

    async def test_success_on_first_attempt(self):
        """When create_application succeeds immediately, no retry occurs."""
        mock_service = MagicMock()
        mock_service.create_application = AsyncMock(return_value=None)

        entry = _make_entry()
        await create_application_with_retry(mock_service, entry)

        mock_service.create_application.assert_called_once_with(entry)

    async def test_duplicate_error_not_retried(self):
        """DuplicateApplicationError is re-raised immediately without retrying."""
        mock_service = MagicMock()
        mock_service.create_application = AsyncMock(
            side_effect=DuplicateApplicationError("existing-app")
        )

        entry = _make_entry("existing-app")

        with pytest.raises(DuplicateApplicationError) as exc_info:
            await create_application_with_retry(mock_service, entry)

        assert exc_info.value.app_id == "existing-app"
        # Should only be called once — no retry
        mock_service.create_application.assert_called_once()

    async def test_retries_on_transient_error_then_succeeds(self, mock_sleep):
        """Transient errors trigger retries; success on later attempt stops retrying."""
        mock_service = MagicMock()
        mock_service.create_application = AsyncMock(
            side_effect=[RuntimeError("Network timeout"), None]
        )

        entry = _make_entry()
        await create_application_with_retry(mock_service, entry)

        assert mock_service.create_application.call_count == 2
        # Verify backoff delay: 2^0 = 1 second after first failure
        mock_sleep.assert_called_once_with(1)

    async def test_exponential_backoff_delays(self, mock_sleep):
        """Backoff delays follow 2^attempt pattern: 1s, 2s, 4s."""
        mock_service = MagicMock()
        mock_service.create_application = AsyncMock(
            side_effect=[
                RuntimeError("Error 1"),
                RuntimeError("Error 2"),
                None,  # success on third attempt
            ]
        )

        entry = _make_entry()
        await create_application_with_retry(mock_service, entry)

        assert mock_service.create_application.call_count == 3
        # Verify backoff: 2^0=1, 2^1=2
        assert mock_sleep.call_count == 2
        mock_sleep.assert_any_call(1)
        mock_sleep.assert_any_call(2)

    async def test_raises_after_all_retries_exhausted(self, mock_sleep):
        """After max_retries failures, the final exception is raised."""
        mock_service = MagicMock()
        mock_service.create_application = AsyncMock(
            side_effect=RuntimeError("Persistent failure")
        )

        entry = _make_entry()

        with pytest.raises(RuntimeError, match="Persistent failure"):
            await create_application_with_retry(mock_service, entry, max_retries=3)

        assert mock_service.create_application.call_count == 3
        # Should sleep between attempts: 1s, 2s (not after the final failure)
        assert mock_sleep.call_count == 2
        mock_sleep.assert_any_call(1)
        mock_sleep.assert_any_call(2)

    async def test_custom_max_retries(self, mock_sleep):
        """max_retries parameter controls the number of attempts."""
        mock_service = MagicMock()
        mock_service.create_application = AsyncMock(
            side_effect=RuntimeError("Failure")
        )

        entry = _make_entry()

        with pytest.raises(RuntimeError):
            await create_application_with_retry(mock_service, entry, max_retries=5)

        assert mock_service.create_application.call_count == 5
        # Sleep between each attempt except the last: 4 sleeps
        assert mock_sleep.call_count == 4
        # Verify full backoff sequence: 1, 2, 4, 8
        mock_sleep.assert_any_call(1)
        mock_sleep.assert_any_call(2)
        mock_sleep.assert_any_call(4)
        mock_sleep.assert_any_call(8)

    async def test_duplicate_error_on_retry_not_retried(self, mock_sleep):
        """If DuplicateApplicationError occurs on a retry attempt, stop immediately."""
        mock_service = MagicMock()
        mock_service.create_application = AsyncMock(
            side_effect=[
                RuntimeError("Transient error"),
                DuplicateApplicationError("dup-app"),
            ]
        )

        entry = _make_entry("dup-app")

        with pytest.raises(DuplicateApplicationError) as exc_info:
            await create_application_with_retry(mock_service, entry)

        assert exc_info.value.app_id == "dup-app"
        assert mock_service.create_application.call_count == 2
        # Only one sleep (after first transient error)
        mock_sleep.assert_called_once_with(1)
