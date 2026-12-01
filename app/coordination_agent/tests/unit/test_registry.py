# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for the coordinator's registry enrichment reader."""

from __future__ import annotations

from decimal import Decimal

import boto3
import pytest
from moto import mock_aws

from app.coordination_agent.registry import AppNotRegisteredError, RegistryStore

_REGION = "eu-central-1"
_TABLE = "dr-application-registry"


def _registry_item() -> dict:
    return {
        "app_id": "payments",
        "business_unit": "finance",
        "sub_app": "payments-api",
        "primary_region": "eu-central-1",
        "dr_region": "eu-west-1",
        "rpo_hours": Decimal("24"),  # DDB returns numbers as Decimal
        "approval_contacts": ["owner@example.com"],
        "git": {
            "git_provider": "gitlab",
            "primary_repo": "payments",
            "dr_repo": "payments-dr",
            "gitlab_base_url": "https://gitlab.example.com",
        },
        "iac": {
            "iac_provider": "terraform",
            "primary_location": "payments-tf-state",
            "secondary_location": "payments-tf-state-dr",
        },
        # Control-panel-only fields the coordinator must ignore:
        "current_state": "primary_active",
        "created_at": "2026-01-01T00:00:00Z",
    }


@pytest.fixture
def ddb():
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name=_REGION)
        resource.create_table(
            TableName=_TABLE,
            KeySchema=[{"AttributeName": "app_id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "app_id", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        yield resource


def test_get_app_registry_projects_nested_schema(ddb):
    ddb.Table(_TABLE).put_item(Item=_registry_item())
    store = RegistryStore(region=_REGION, table_name=_TABLE, ddb_resource=ddb)

    registry = store.get_app_registry("payments")

    assert registry.app_id == "payments"
    assert registry.business_unit == "finance"
    assert registry.rpo_hours == 24
    assert isinstance(registry.rpo_hours, int)
    assert registry.git.git_provider == "gitlab"
    assert registry.git.gitlab_base_url == "https://gitlab.example.com"
    assert registry.iac.iac_provider == "terraform"
    assert registry.iac.primary_location == "payments-tf-state"


def test_get_app_registry_ignores_control_panel_fields(ddb):
    # extra="forbid" on AppRegistry would raise if control-panel fields leaked in.
    ddb.Table(_TABLE).put_item(Item=_registry_item())
    store = RegistryStore(region=_REGION, table_name=_TABLE, ddb_resource=ddb)

    registry = store.get_app_registry("payments")

    assert not hasattr(registry, "current_state")


def test_get_app_registry_missing_app_raises(ddb):
    store = RegistryStore(region=_REGION, table_name=_TABLE, ddb_resource=ddb)
    with pytest.raises(AppNotRegisteredError):
        store.get_app_registry("does-not-exist")
