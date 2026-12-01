# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Read-only Terraform state tool for Strands Agent.

This module provides a generic read-only Terraform state caller. It is used to
pull workspace/remote state and discover which AWS resources an application uses.

It supports two state sources, selected via the ``source`` argument:

* ``tfc`` (default) - Terraform Cloud API. Supports the full set of operations
  (get_state, get_workspace, list_runs, get_run, get_plan).
* ``s3``           - Terraform state stored in an S3 remote-state backend. Only
  the ``get_state`` operation is supported (S3 has no concept of runs/plans).
  This is the alternative for customers who use the S3 backend instead of
  Terraform Cloud.

Args (via event):
    source (str, optional): "tfc" (default) or "s3".
    operation (str): For tfc: one of "get_state", "get_workspace", "list_runs",
        "get_run", "get_plan". For s3: only "get_state".
    organization (str): TF Cloud organization name (required for source=tfc).
    workspace (str): TF Cloud workspace name (required for source=tfc).
    params (dict, optional): Additional parameters.
        - tfc: e.g. {"run_id": "..."} for get_run/get_plan.
        - s3:  {"bucket": "...", "key": "path/to/terraform.tfstate",
                "region": "eu-central-1" (optional)}

Returns:
    {"status": "success", "content": [{"text": "<JSON API response / state>"}]}
    {"status": "error", "content": [{"text": "Error message"}]}
"""

import json
import os
import logging

import boto3
import urllib3

logger = logging.getLogger(__name__)

TFC_BASE_URL = "https://app.terraform.io/api/v2"
SECRET_ARN = os.environ.get("TFC_TOKEN_SECRET_ARN")
DEFAULT_REGION = os.environ.get("REGION", "eu-central-1")

http = urllib3.PoolManager()

ALLOWED_SOURCES = ("tfc", "s3")
TFC_ALLOWED_OPERATIONS = ("get_state", "get_workspace", "list_runs", "get_run", "get_plan")
S3_ALLOWED_OPERATIONS = ("get_state",)


def _error(message):
    return {"status": "error", "content": [{"type": "text", "text": message}]}


def _success(text):
    return {"status": "success", "content": [{"type": "text", "text": text}]}


def _get_token():
    client = boto3.client("secretsmanager")
    return client.get_secret_value(SecretId=SECRET_ARN)["SecretString"]


def _tfc_request(path, token):
    response = http.request(
        "GET",
        f"{TFC_BASE_URL}{path}",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/vnd.api+json",
        },
    )
    if response.status != 200:
        logger.error("TFC API error: path=%s, status=%d, body=%s", path, response.status, response.data.decode()[:500])
        return None, f"TF Cloud API returned {response.status}: {response.data.decode()}"
    return json.loads(response.data.decode()), None


def _handle_s3(operation, params):
    """Read Terraform state from an S3 remote-state backend."""
    if operation not in S3_ALLOWED_OPERATIONS:
        return _error(
            f"Operation '{operation}' not supported for source 's3'. "
            f"Allowed: {', '.join(S3_ALLOWED_OPERATIONS)}"
        )

    bucket = params.get("bucket")
    key = params.get("key")
    if not bucket or not key:
        return _error("source 's3' requires 'bucket' and 'key' in params.")

    region = params.get("region", DEFAULT_REGION)
    logger.info("Reading TF state from s3://%s/%s (region=%s)", bucket, key, region)

    s3 = boto3.client("s3", region_name=region)
    obj = s3.get_object(Bucket=bucket, Key=key)
    state = obj["Body"].read().decode("utf-8")
    # Validate it parses as JSON so the agent receives a clean payload / clear error.
    json.loads(state)
    return _success(state)


def _handle_tfc(operation, organization, workspace, params):
    """Read state / runs / plans from the Terraform Cloud API."""
    if operation not in TFC_ALLOWED_OPERATIONS:
        return _error(
            f"Operation '{operation}' not allowed for source 'tfc'. "
            f"Allowed: {', '.join(TFC_ALLOWED_OPERATIONS)}"
        )

    if operation in ("get_state", "get_workspace", "list_runs") and (not organization or not workspace):
        return _error("source 'tfc' requires 'organization' and 'workspace'.")

    token = _get_token()

    if operation == "get_workspace":
        data, err = _tfc_request(f"/organizations/{organization}/workspaces/{workspace}", token)
        if err:
            return _error(err)
        return _success(json.dumps(data))

    if operation == "get_state":
        # First get the workspace ID
        data, err = _tfc_request(f"/organizations/{organization}/workspaces/{workspace}", token)
        if err:
            return _error(err)
        workspace_id = data["data"]["id"]

        # Then get the current state version
        data, err = _tfc_request(f"/workspaces/{workspace_id}/current-state-version", token)
        if err:
            return _error(err)

        # Download the actual state JSON
        download_url = data["data"]["attributes"]["hosted-state-download-url"]
        state_resp = http.request("GET", download_url, headers={"Authorization": f"Bearer {token}"})
        if state_resp.status != 200:
            return _error(f"Failed to download state: {state_resp.status}")
        return _success(state_resp.data.decode())

    if operation == "list_runs":
        data, err = _tfc_request(f"/organizations/{organization}/workspaces/{workspace}", token)
        if err:
            return _error(err)
        workspace_id = data["data"]["id"]

        data, err = _tfc_request(f"/workspaces/{workspace_id}/runs?page[size]=10", token)
        if err:
            return _error(err)
        return _success(json.dumps(data))

    if operation == "get_run":
        run_id = params["run_id"]
        data, err = _tfc_request(f"/runs/{run_id}", token)
        if err:
            return _error(err)
        return _success(json.dumps(data))

    if operation == "get_plan":
        run_id = params["run_id"]
        data, err = _tfc_request(f"/runs/{run_id}/plan", token)
        if err:
            return _error(err)
        return _success(json.dumps(data))


def lambda_handler(event, context):
    source = event.get("source", "tfc")
    operation = event["operation"]
    organization = event.get("organization")
    workspace = event.get("workspace")
    params = event.get("params", {}) or {}

    logger.info(
        "TF state tool invoked: source=%s, org=%s, workspace=%s, operation=%s",
        source, organization, workspace, operation,
    )

    if source not in ALLOWED_SOURCES:
        return _error(f"Source '{source}' not allowed. Allowed: {', '.join(ALLOWED_SOURCES)}")

    try:
        if source == "s3":
            return _handle_s3(operation, params)
        return _handle_tfc(operation, organization, workspace, params)
    except Exception as e:
        return _error(f"{type(e).__name__}: {str(e)}")
