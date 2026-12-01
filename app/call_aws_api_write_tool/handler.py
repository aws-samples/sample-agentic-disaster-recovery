# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Write AWS API tool for Strands Agent.

This module provides a generic AWS API caller restricted to an explicit
allowlist of write operations used during DR failover/failback.

Args (via event):
    service (str): AWS service name (e.g. "ec2", "backup", "secretsmanager")
    operation (str): API operation in PascalCase (e.g. "StopInstances")
    parameters (dict): Parameters to pass to the API call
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

ALLOWED_OPERATIONS = {
    "ec2": ["StopInstances", "StartInstances"],
    "backup": ["StartBackupJob"],
    "secretsmanager": ["ReplicateSecretToRegions"],
    "acm": ["ImportCertificate"],
    "iam": ["UploadServerCertificate"],
}


def _json_serial(obj):
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, bytes):
        return obj.decode("utf-8", errors="replace")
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

    print(f"Received request: service={service}, operation={operation}, region={region}, parameters={json.dumps(parameters, default=str)}")

    allowed_ops = ALLOWED_OPERATIONS.get(service, [])
    if operation not in allowed_ops:
        logger.warning(f"REJECTED: {service}:{operation} not in allowlist")
        return {
            "status": "error",
            "content": [{"type": "text", "text": f"Operation '{service}:{operation}' not allowed. Allowed operations: {json.dumps(ALLOWED_OPERATIONS)}"}],
        }

    try:
        client = boto3.client(service, region_name=region)
        method = getattr(client, _to_snake_case(operation))
        logger.info(f"Executing: {service}.{_to_snake_case(operation)}() in {region}")
        response = method(**(parameters or {}))
        response.pop("ResponseMetadata", None)

        logger.info(f"SUCCESS: {service}:{operation} - response keys: {list(response.keys())}")
        return {
            "status": "success",
            "content": [{"type": "text", "text": json.dumps(response, default=_json_serial)}],
        }
    except Exception as e:
        logger.error(f"FAILED: {service}:{operation} - {type(e).__name__}: {str(e)}")
        return {
            "status": "error",
            "content": [{"type": "text", "text": f"{type(e).__name__}: {str(e)}"}],
        }
