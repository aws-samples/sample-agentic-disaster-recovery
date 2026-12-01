"""Tests for the AppRegistryEntry model — backward compatibility and new fields."""

import pytest
from models.registry import AppRegistryEntry


# Minimal valid data representing an existing entry without the new fields
EXISTING_ENTRY_DATA = {
    "app_id": "payments-service",
    "business_unit": "payments",
    "tf_organization": "acme-corp",
    "tf_workspace": "payments-infra",
    "primary_region": "us-east-1",
    "dr_region": "us-west-2",
    "rpo_hours": 4.0,
    "approval_contacts": ["owner@example.com"],
    "current_state": "primary_active",
}


class TestBackwardCompatibility:
    """Existing entries without new fields should still parse correctly."""

    def test_existing_entry_without_new_fields(self):
        """Entries lacking dr_tf_workspace, primary_repo, dr_repo, created_at should parse."""
        entry = AppRegistryEntry.model_validate(EXISTING_ENTRY_DATA)
        assert entry.app_id == "payments-service"
        assert entry.dr_tf_workspace is None
        assert entry.primary_repo is None
        assert entry.dr_repo is None
        assert entry.created_at is None

    def test_existing_entry_preserves_all_original_fields(self):
        """All original fields remain accessible and correct."""
        entry = AppRegistryEntry.model_validate(EXISTING_ENTRY_DATA)
        assert entry.business_unit == "payments"
        assert entry.tf_organization == "acme-corp"
        assert entry.tf_workspace == "payments-infra"
        assert entry.primary_region == "us-east-1"
        assert entry.dr_region == "us-west-2"
        assert entry.rpo_hours == 4.0
        assert entry.approval_contacts == ["owner@example.com"]
        assert entry.current_state == "primary_active"
        assert entry.last_failover is None
        assert entry.sub_app is None


class TestNewFields:
    """New optional fields work when provided."""

    def test_entry_with_all_new_fields(self):
        """Entry with all new fields populated."""
        data = {
            **EXISTING_ENTRY_DATA,
            "dr_tf_workspace": "payments-infra-dr",
            "primary_repo": "payments-terraform",
            "dr_repo": "payments-terraform-dr",
            "created_at": "2025-01-15T10:30:00.000Z",
        }
        entry = AppRegistryEntry.model_validate(data)
        assert entry.dr_tf_workspace == "payments-infra-dr"
        assert entry.primary_repo == "payments-terraform"
        assert entry.dr_repo == "payments-terraform-dr"
        assert entry.created_at == "2025-01-15T10:30:00.000Z"

    def test_entry_with_partial_new_fields(self):
        """Entry with only some new fields populated."""
        data = {
            **EXISTING_ENTRY_DATA,
            "dr_tf_workspace": "payments-infra-dr",
        }
        entry = AppRegistryEntry.model_validate(data)
        assert entry.dr_tf_workspace == "payments-infra-dr"
        assert entry.primary_repo is None
        assert entry.dr_repo is None
        assert entry.created_at is None

    def test_new_fields_serialize_correctly(self):
        """New fields appear in serialized output when set."""
        data = {
            **EXISTING_ENTRY_DATA,
            "dr_tf_workspace": "ws-dr",
            "primary_repo": "repo-primary",
            "dr_repo": "repo-dr",
            "created_at": "2025-06-01T00:00:00Z",
        }
        entry = AppRegistryEntry.model_validate(data)
        dumped = entry.model_dump()
        assert dumped["dr_tf_workspace"] == "ws-dr"
        assert dumped["primary_repo"] == "repo-primary"
        assert dumped["dr_repo"] == "repo-dr"
        assert dumped["created_at"] == "2025-06-01T00:00:00Z"

    def test_none_fields_serialize_as_none(self):
        """When new fields are None, they serialize as None."""
        entry = AppRegistryEntry.model_validate(EXISTING_ENTRY_DATA)
        dumped = entry.model_dump()
        assert dumped["dr_tf_workspace"] is None
        assert dumped["primary_repo"] is None
        assert dumped["dr_repo"] is None
        assert dumped["created_at"] is None
