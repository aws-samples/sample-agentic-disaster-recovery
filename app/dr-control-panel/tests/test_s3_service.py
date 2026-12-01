"""Tests for the S3Service — upload, verify, and delete operations."""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from botocore.exceptions import ClientError

from services.s3_service import S3Service, MAX_FILE_SIZE_BYTES


@pytest.fixture(autouse=True)
def clear_settings_cache():
    """Clear the lru_cache on get_settings before each test."""
    from config import get_settings
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def mock_settings(monkeypatch):
    """Set environment variables for settings."""
    monkeypatch.setenv("PLANS_BUCKET", "test-plans-bucket")
    monkeypatch.setenv("REGION", "eu-central-1")


@pytest.fixture
def s3_service(mock_settings):
    """Create an S3Service instance with test settings."""
    return S3Service()


class TestUploadMrdrPlan:
    """Tests for S3Service.upload_mrdr_plan."""

    async def test_upload_success_returns_s3_uri(self, s3_service):
        """Successful upload returns the expected S3 URI."""
        mock_client = AsyncMock()
        mock_client.put_object = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with patch.object(s3_service._session, "client", return_value=mock_client):
            result = await s3_service.upload_mrdr_plan(
                app_id="my-app",
                file_content=b"fake xlsx content",
                content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )

        assert result == "s3://test-plans-bucket/my-app/mrdr-plan.xlsx"
        mock_client.put_object.assert_called_once_with(
            Bucket="test-plans-bucket",
            Key="my-app/mrdr-plan.xlsx",
            Body=b"fake xlsx content",
            ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    async def test_upload_rejects_file_exceeding_10mb(self, s3_service):
        """Files exceeding 10 MB are rejected with ValueError before upload."""
        oversized_content = b"x" * (MAX_FILE_SIZE_BYTES + 1)

        with pytest.raises(ValueError, match="exceeds the maximum allowed size"):
            await s3_service.upload_mrdr_plan(
                app_id="my-app",
                file_content=oversized_content,
                content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )

    async def test_upload_accepts_file_at_exactly_10mb(self, s3_service):
        """Files at exactly 10 MB are accepted."""
        content = b"x" * MAX_FILE_SIZE_BYTES

        mock_client = AsyncMock()
        mock_client.put_object = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with patch.object(s3_service._session, "client", return_value=mock_client):
            result = await s3_service.upload_mrdr_plan(
                app_id="my-app",
                file_content=content,
                content_type="application/octet-stream",
            )

        assert result == "s3://test-plans-bucket/my-app/mrdr-plan.xlsx"

    async def test_upload_propagates_s3_error(self, s3_service):
        """S3 errors propagate to the caller."""
        mock_client = AsyncMock()
        mock_client.put_object = AsyncMock(
            side_effect=ClientError(
                {"Error": {"Code": "InternalError", "Message": "Service unavailable"}},
                "PutObject",
            )
        )
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with patch.object(s3_service._session, "client", return_value=mock_client):
            with pytest.raises(ClientError):
                await s3_service.upload_mrdr_plan(
                    app_id="my-app",
                    file_content=b"data",
                    content_type="application/octet-stream",
                )


class TestVerifyUpload:
    """Tests for S3Service.verify_upload."""

    async def test_verify_returns_true_when_object_exists(self, s3_service):
        """HEAD request succeeds — object exists."""
        mock_client = AsyncMock()
        mock_client.head_object = AsyncMock(return_value={"ContentLength": 100})
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with patch.object(s3_service._session, "client", return_value=mock_client):
            result = await s3_service.verify_upload("my-app")

        assert result is True
        mock_client.head_object.assert_called_once_with(
            Bucket="test-plans-bucket", Key="my-app/mrdr-plan.xlsx"
        )

    async def test_verify_returns_false_when_object_not_found(self, s3_service):
        """HEAD request returns 404 — object not found."""
        mock_client = AsyncMock()
        mock_client.head_object = AsyncMock(
            side_effect=ClientError(
                {"Error": {"Code": "404", "Message": "Not Found"}},
                "HeadObject",
            )
        )
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with patch.object(s3_service._session, "client", return_value=mock_client):
            result = await s3_service.verify_upload("my-app")

        assert result is False

    async def test_verify_raises_on_non_404_error(self, s3_service):
        """Non-404 S3 errors propagate."""
        mock_client = AsyncMock()
        mock_client.head_object = AsyncMock(
            side_effect=ClientError(
                {"Error": {"Code": "403", "Message": "Forbidden"}},
                "HeadObject",
            )
        )
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with patch.object(s3_service._session, "client", return_value=mock_client):
            with pytest.raises(ClientError):
                await s3_service.verify_upload("my-app")


class TestDeleteMrdrPlan:
    """Tests for S3Service.delete_mrdr_plan."""

    async def test_delete_calls_delete_object(self, s3_service):
        """Delete calls S3 delete_object with the correct key."""
        mock_client = AsyncMock()
        mock_client.delete_object = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with patch.object(s3_service._session, "client", return_value=mock_client):
            await s3_service.delete_mrdr_plan("my-app")

        mock_client.delete_object.assert_called_once_with(
            Bucket="test-plans-bucket", Key="my-app/mrdr-plan.xlsx"
        )

    async def test_delete_propagates_s3_error(self, s3_service):
        """S3 errors during delete propagate to the caller."""
        mock_client = AsyncMock()
        mock_client.delete_object = AsyncMock(
            side_effect=ClientError(
                {"Error": {"Code": "InternalError", "Message": "Service unavailable"}},
                "DeleteObject",
            )
        )
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)

        with patch.object(s3_service._session, "client", return_value=mock_client):
            with pytest.raises(ClientError):
                await s3_service.delete_mrdr_plan("my-app")


class TestKeyFormat:
    """Test that the S3 key format is correct."""

    def test_build_key_format(self, s3_service):
        """Key is {app_id}/mrdr-plan.xlsx."""
        assert s3_service._build_key("my-app") == "my-app/mrdr-plan.xlsx"
        assert s3_service._build_key("test_app_123") == "test_app_123/mrdr-plan.xlsx"
