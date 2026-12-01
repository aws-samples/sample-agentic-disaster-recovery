# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for the call_cfn_api tool.

Covers:
* DescribeStacks against a created stack.
* ListStackResources returns provisioned resources.
* Read-only allowlist rejects mutating operations (e.g. CreateStack).
* Output shape stability (status / content[*].type / text).
"""

from __future__ import annotations

import json

import boto3
import pytest
from moto import mock_aws

import handler


_REGION = "eu-central-1"
_STACK_NAME = "payments-app-prod"

_TEMPLATE = json.dumps(
    {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Resources": {
            "AppTopic": {
                "Type": "AWS::SNS::Topic",
                "Properties": {"TopicName": "payments-events"},
            }
        },
    }
)


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REGION", _REGION)
    monkeypatch.setattr(handler, "DEFAULT_REGION", _REGION)


def _create_stack() -> None:
    cfn = boto3.client("cloudformation", region_name=_REGION)
    cfn.create_stack(StackName=_STACK_NAME, TemplateBody=_TEMPLATE)


@mock_aws
def test_describe_stacks() -> None:
    _create_stack()
    result = handler.lambda_handler(
        {"operation": "DescribeStacks", "parameters": {"StackName": _STACK_NAME}, "region": _REGION},
        None,
    )
    assert result["status"] == "success"
    assert result["content"][0]["type"] == "text"
    payload = json.loads(result["content"][0]["text"])
    assert payload["Stacks"][0]["StackName"] == _STACK_NAME


@mock_aws
def test_list_stack_resources() -> None:
    _create_stack()
    result = handler.lambda_handler(
        {"operation": "ListStackResources", "parameters": {"StackName": _STACK_NAME}, "region": _REGION},
        None,
    )
    assert result["status"] == "success"
    payload = json.loads(result["content"][0]["text"])
    types = [r["ResourceType"] for r in payload["StackResourceSummaries"]]
    assert "AWS::SNS::Topic" in types


def test_mutating_operation_rejected() -> None:
    result = handler.lambda_handler(
        {"operation": "CreateStack", "parameters": {"StackName": _STACK_NAME}},
        None,
    )
    assert result["status"] == "error"
    assert "not allowed" in result["content"][0]["text"]


def test_unknown_stack_returns_error() -> None:
    with mock_aws():
        result = handler.lambda_handler(
            {"operation": "DescribeStacks", "parameters": {"StackName": "does-not-exist"}, "region": _REGION},
            None,
        )
    assert result["status"] == "error"
