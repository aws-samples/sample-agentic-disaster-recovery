"""Tests for DynamoService.create_application method."""

import re
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from botocore.exceptions import ClientError

from models.onboarding import DuplicateApplicationError
from models.registry import AppRegistryEntry


def _make_entry(app_id: str = "test-app") -> AppRegistryEntry:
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
def dynamo_service():
    """Create a DynamoService with mocked settings."""
    with patch("services.dynamo_service.get_settings") as mock_settings:
        mock_settings.return_value = MagicMock(
            EXECUTIONS_TABLE_NAME="dr_executions",
            TASKS_TABLE_NAME="dr_tasks",
            APPROVALS_TABLE_NAME="dr_approvals",
            REGISTRY_TABLE_NAME="dr-application-registry",
            REGION="us-east-1",
        )
        from services.dynamo_service import DynamoService

        return DynamoService()


class TestCreateApplication:
    """Tests for DynamoService.create_application."""

    async def test_create_application_success(self, dynamo_service):
        """Successful creation calls put_item with correct condition expression."""
        entry = _make_entry("my-new-app")

        mock_table = AsyncMock()
        mock_table.put_item = AsyncMock(return_value={})

        mock_dynamodb = AsyncMock()
        mock_dynamodb.Table = AsyncMock(return_value=mock_table)

        # Patch _resource to return our mock
        async def _mock_resource():
            return mock_dynamodb

        class MockCtx:
            async def __aenter__(self):
                return mock_dynamodb

            async def __aexit__(self, *args):
                pass

        dynamo_service._resource = lambda: MockCtx()

        await dynamo_service.create_application(entry)

        # Verify put_item was called with the correct condition
        mock_table.put_item.assert_called_once()
        call_kwargs = mock_table.put_item.call_args[1]
        assert call_kwargs["ConditionExpression"] == "attribute_not_exists(app_id)"

    async def test_create_application_sets_current_state(self, dynamo_service):
        """create_application forces current_state to 'primary_active'."""
        # Create entry with a different state to verify override
        entry = AppRegistryEntry(
            app_id="state-test-app",
            business_unit="test",
            tf_organization="org",
            tf_workspace="ws",
            primary_region="us-east-1",
            dr_region="eu-west-1",
            rpo_hours=2.0,
            approval_contacts=["test@example.com"],
            current_state="dr_active",  # intentionally different
        )

        mock_table = AsyncMock()
        mock_table.put_item = AsyncMock(return_value={})

        mock_dynamodb = AsyncMock()
        mock_dynamodb.Table = AsyncMock(return_value=mock_table)

        class MockCtx:
            async def __aenter__(self):
                return mock_dynamodb

            async def __aexit__(self, *args):
                pass

        dynamo_service._resource = lambda: MockCtx()

        await dynamo_service.create_application(entry)

        call_kwargs = mock_table.put_item.call_args[1]
        item = call_kwargs["Item"]
        assert item["current_state"] == "primary_active"

    async def test_create_application_sets_created_at_iso8601(self, dynamo_service):
        """create_application sets created_at to a valid ISO 8601 UTC timestamp."""
        entry = _make_entry("timestamp-app")

        mock_table = AsyncMock()
        mock_table.put_item = AsyncMock(return_value={})

        mock_dynamodb = AsyncMock()
        mock_dynamodb.Table = AsyncMock(return_value=mock_table)

        class MockCtx:
            async def __aenter__(self):
                return mock_dynamodb

            async def __aexit__(self, *args):
                pass

        dynamo_service._resource = lambda: MockCtx()

        await dynamo_service.create_application(entry)

        call_kwargs = mock_table.put_item.call_args[1]
        item = call_kwargs["Item"]
        # Verify ISO 8601 format with milliseconds and Z suffix
        iso_pattern = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$"
        assert re.match(iso_pattern, item["created_at"]), (
            f"created_at '{item['created_at']}' doesn't match ISO 8601 format"
        )

    async def test_create_application_duplicate_raises_error(self, dynamo_service):
        """When app_id already exists, DuplicateApplicationError is raised."""
        entry = _make_entry("existing-app")

        error_response = {
            "Error": {
                "Code": "ConditionalCheckFailedException",
                "Message": "The conditional request failed",
            }
        }
        mock_table = AsyncMock()
        mock_table.put_item = AsyncMock(
            side_effect=ClientError(error_response, "PutItem")
        )

        mock_dynamodb = AsyncMock()
        mock_dynamodb.Table = AsyncMock(return_value=mock_table)

        class MockCtx:
            async def __aenter__(self):
                return mock_dynamodb

            async def __aexit__(self, *args):
                pass

        dynamo_service._resource = lambda: MockCtx()

        with pytest.raises(DuplicateApplicationError) as exc_info:
            await dynamo_service.create_application(entry)

        assert exc_info.value.app_id == "existing-app"
        assert "existing-app" in str(exc_info.value)

    async def test_create_application_other_client_error_reraises(self, dynamo_service):
        """Non-conditional ClientErrors are re-raised without wrapping."""
        entry = _make_entry("error-app")

        error_response = {
            "Error": {
                "Code": "ProvisionedThroughputExceededException",
                "Message": "Rate exceeded",
            }
        }
        mock_table = AsyncMock()
        mock_table.put_item = AsyncMock(
            side_effect=ClientError(error_response, "PutItem")
        )

        mock_dynamodb = AsyncMock()
        mock_dynamodb.Table = AsyncMock(return_value=mock_table)

        class MockCtx:
            async def __aenter__(self):
                return mock_dynamodb

            async def __aexit__(self, *args):
                pass

        dynamo_service._resource = lambda: MockCtx()

        with pytest.raises(ClientError) as exc_info:
            await dynamo_service.create_application(entry)

        assert exc_info.value.response["Error"]["Code"] == "ProvisionedThroughputExceededException"

    async def test_create_application_generic_exception_reraises(self, dynamo_service):
        """Generic exceptions are logged and re-raised."""
        entry = _make_entry("fail-app")

        mock_table = AsyncMock()
        mock_table.put_item = AsyncMock(
            side_effect=RuntimeError("Network timeout")
        )

        mock_dynamodb = AsyncMock()
        mock_dynamodb.Table = AsyncMock(return_value=mock_table)

        class MockCtx:
            async def __aenter__(self):
                return mock_dynamodb

            async def __aexit__(self, *args):
                pass

        dynamo_service._resource = lambda: MockCtx()

        with pytest.raises(RuntimeError, match="Network timeout"):
            await dynamo_service.create_application(entry)

    async def test_create_application_item_contains_entry_fields(self, dynamo_service):
        """The PutItem call includes all non-None fields from the entry."""
        entry = AppRegistryEntry(
            app_id="full-app",
            business_unit="payments",
            sub_app="sub-service",
            tf_organization="org",
            tf_workspace="ws",
            dr_tf_workspace="ws-dr",
            primary_repo="repo-primary",
            dr_repo="repo-dr",
            primary_region="eu-central-1",
            dr_region="eu-west-1",
            rpo_hours=8.0,
            approval_contacts=["a@b.com", "c@d.com"],
            current_state="dr_active",  # will be overridden
        )

        mock_table = AsyncMock()
        mock_table.put_item = AsyncMock(return_value={})

        mock_dynamodb = AsyncMock()
        mock_dynamodb.Table = AsyncMock(return_value=mock_table)

        class MockCtx:
            async def __aenter__(self):
                return mock_dynamodb

            async def __aexit__(self, *args):
                pass

        dynamo_service._resource = lambda: MockCtx()

        await dynamo_service.create_application(entry)

        call_kwargs = mock_table.put_item.call_args[1]
        item = call_kwargs["Item"]
        assert item["app_id"] == "full-app"
        assert item["business_unit"] == "payments"
        assert item["sub_app"] == "sub-service"
        assert item["tf_organization"] == "org"
        assert item["tf_workspace"] == "ws"
        assert item["dr_tf_workspace"] == "ws-dr"
        assert item["primary_repo"] == "repo-primary"
        assert item["dr_repo"] == "repo-dr"
        assert item["primary_region"] == "eu-central-1"
        assert item["dr_region"] == "eu-west-1"
        assert item["rpo_hours"] == 8.0
        assert item["approval_contacts"] == ["a@b.com", "c@d.com"]
        # Overridden fields
        assert item["current_state"] == "primary_active"
        assert "created_at" in item
