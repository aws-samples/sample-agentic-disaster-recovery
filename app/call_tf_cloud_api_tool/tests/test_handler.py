# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for the call_tf_cloud_api tool.

Covers:
* S3 remote-state backend (new capability): get_state reads a .tfstate object.
* S3 validation: missing bucket/key, unsupported operation.
* Invalid source discriminator.
* Terraform Cloud backward compatibility: get_workspace via mocked HTTP.
* Output shape stability (status / content[*].type / text).
"""

from __future__ import annotations

import json
from unittest import mock

import boto3
import pytest
from moto import mock_aws

import handler


_REGION = "eu-central-1"
_BUCKET = "customer-tfstate-bucket"
_KEY = "env/payments-app/terraform.tfstate"

_SAMPLE_STATE = {
    "version": 4,
    "terraform_version": "1.9.0",
    "resources": [
        {"type": "aws_db_instance", "name": "primary", "instances": [{"attributes": {"id": "payments-db"}}]},
    ],
}


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REGION", _REGION)
    monkeypatch.setattr(handler, "DEFAULT_REGION", _REGION)


@mock_aws
def test_s3_get_state_returns_state() -> None:
    s3 = boto3.client("s3", region_name=_REGION)
    s3.create_bucket(
        Bucket=_BUCKET,
        CreateBucketConfiguration={"LocationConstraint": _REGION},
    )
    s3.put_object(Bucket=_BUCKET, Key=_KEY, Body=json.dumps(_SAMPLE_STATE).encode())

    result = handler.lambda_handler(
        {
            "source": "s3",
            "operation": "get_state",
            "params": {"bucket": _BUCKET, "key": _KEY, "region": _REGION},
        },
        None,
    )

    assert result["status"] == "success"
    assert result["content"][0]["type"] == "text"
    assert json.loads(result["content"][0]["text"]) == _SAMPLE_STATE


@mock_aws
def test_s3_missing_bucket_or_key_errors() -> None:
    result = handler.lambda_handler(
        {"source": "s3", "operation": "get_state", "params": {"key": _KEY}},
        None,
    )
    assert result["status"] == "error"
    assert "bucket" in result["content"][0]["text"].lower()


def test_s3_unsupported_operation_errors() -> None:
    result = handler.lambda_handler(
        {"source": "s3", "operation": "list_runs", "params": {"bucket": _BUCKET, "key": _KEY}},
        None,
    )
    assert result["status"] == "error"
    assert "list_runs" in result["content"][0]["text"]


def test_invalid_source_errors() -> None:
    result = handler.lambda_handler({"source": "gcs", "operation": "get_state"}, None)
    assert result["status"] == "error"
    assert "gcs" in result["content"][0]["text"]


def test_tfc_default_source_get_workspace() -> None:
    """TFC path still works (source defaults to tfc) — backward compatibility."""
    fake_resp = mock.Mock()
    fake_resp.status = 200
    fake_resp.data = json.dumps({"data": {"id": "ws-123", "attributes": {}}}).encode()

    with mock.patch.object(handler, "_get_token", return_value="tok"), \
         mock.patch.object(handler.http, "request", return_value=fake_resp):
        result = handler.lambda_handler(
            {"organization": "acme", "workspace": "payments-app-prod", "operation": "get_workspace"},
            None,
        )

    assert result["status"] == "success"
    assert json.loads(result["content"][0]["text"])["data"]["id"] == "ws-123"


def test_tfc_requires_org_and_workspace() -> None:
    result = handler.lambda_handler({"operation": "get_state"}, None)
    assert result["status"] == "error"
    assert "organization" in result["content"][0]["text"].lower()
