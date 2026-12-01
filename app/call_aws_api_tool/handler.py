# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Read-only AWS API tool for Strands Agent.

This module provides a generic read-only AWS API caller via boto3.
Only operations starting with Describe*, List*, or Get* are permitted.

Args (via event):
    service (str): AWS service name (e.g. "ec2", "rds", "secretsmanager")
    operation (str): API operation in PascalCase (e.g. "DescribeDBSnapshots")
    parameters (dict, optional): Parameters to pass to the API call
    region (str, optional): AWS region to target (defaults to REGION env var)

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

default_region = os.environ.get("REGION", "eu-central-1")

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
    service = event["service"]
    operation = event["operation"]
    parameters = event.get("parameters", {})
    region = event.get("region", default_region)

    if not operation.lower().startswith(ALLOWED_PREFIXES):
        return {
            "status": "error",
            "content": [{"type": "text", "text": f"Operation '{operation}' not allowed. Only read-only operations (Describe*, List*, Get*) are permitted."}],
        }

    try:
        client = boto3.client(service, region_name=region)
        method = getattr(client, _to_snake_case(operation))
        response = method(**(parameters or {}))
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
