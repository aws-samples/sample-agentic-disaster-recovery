# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Read-only AWS CloudFormation tool for Strands Agent.

This module provides a read-only CloudFormation caller via boto3. It is the
alternative to the Terraform state tool for customers who use CloudFormation
(rather than Terraform) as their IaC. Agents use it to discover which AWS
resources an application's stack(s) provision, so DR readiness / validation
checks can be run against them.

Only read-only CloudFormation operations (Describe*, List*, Get*) are permitted.

Args (via event):
    operation (str): CloudFormation API operation in PascalCase
        (e.g. "DescribeStacks", "ListStackResources", "GetTemplate").
    parameters (dict, optional): Parameters to pass to the API call
        (e.g. {"StackName": "payments-app-prod"}).
    region (str, optional): AWS region to target (defaults to REGION env var).

Returns:
    {"status": "success", "content": [{"text": "<JSON API response>"}]}
    {"status": "error", "content": [{"text": "Error message"}]}
"""

import json
import re
import os
import logging
from datetime import datetime, date

import boto3

logger = logging.getLogger(__name__)

DEFAULT_REGION = os.environ.get("REGION", "eu-central-1")

ALLOWED_PREFIXES = ("describe", "list", "get")


def _json_serial(obj):
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    raise TypeError(f"Type {type(obj)} not serializable")


def _to_snake_case(name: str) -> str:
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", name)
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s)
    return s.lower()


def lambda_handler(event, context):
    operation = event["operation"]
    parameters = event.get("parameters", {}) or {}
    region = event.get("region", DEFAULT_REGION)

    logger.info("CFN tool invoked: operation=%s, region=%s", operation, region)

    if not operation.lower().startswith(ALLOWED_PREFIXES):
        return {
            "status": "error",
            "content": [{"type": "text", "text": f"Operation '{operation}' not allowed. Only read-only CloudFormation operations (Describe*, List*, Get*) are permitted."}],
        }

    try:
        client = boto3.client("cloudformation", region_name=region)
        method = getattr(client, _to_snake_case(operation))
        response = method(**parameters)
        response.pop("ResponseMetadata", None)

        return {
            "status": "success",
            "content": [{"type": "text", "text": json.dumps(response, default=_json_serial)}],
        }
    except Exception as e:
        return {
            "status": "error",
            "content": [{"type": "text", "text": f"{type(e).__name__}: {str(e)}"}],
        }
