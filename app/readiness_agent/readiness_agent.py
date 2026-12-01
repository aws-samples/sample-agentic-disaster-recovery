# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

from strands import Agent, tool
from strands.models import BedrockModel
from strands.tools.mcp import MCPClient

import os
import boto3
import logging

import time
import json

from bedrock_agentcore.runtime import BedrockAgentCoreApp

from utils.streamable_http_sigv4 import streamablehttp_client_with_sigv4

logger = logging.getLogger(__name__)
region = os.environ.get("REGION", "eu-central-1")
app = BedrockAgentCoreApp()
session = boto3.Session(region_name=region)

mcp_url = os.environ.get("MCP_URL")
def _make_mcp_client():
    return MCPClient(lambda: streamablehttp_client_with_sigv4(
        url=mcp_url,
        credentials=session.get_credentials(),
        service="bedrock-agentcore",
        region=region,
    ))

model_id = os.environ.get("MODEL_ID", "eu.anthropic.claude-sonnet-5")
model = BedrockModel(
    model_id=model_id,
    boto_session=session
    )

base_system_prompt = """You are the Readiness Agent in the Agentic Disaster Recovery platform. Your job is to verify that all prerequisites for a DR failover are met before any infrastructure changes begin.

You are STRICTLY READ-ONLY. You check, verify, and report. You never create, modify, or delete any resource. If a check fails and remediation is needed, report the failure with a remediation suggestion.

## Workflow

You receive an application registry entry from the Coordination Agent containing:
- app_id, tf_organization, tf_workspace
- primary_region, dr_region, rpo_hours

Follow these steps:
1. Discover the application's resource inventory from its Infrastructure-as-Code (IaC) state. The registry entry tells you which IaC the app uses:
   - **Terraform Cloud**: call `call_tf_cloud_api` with `source="tfc"` (default) and the EXACT tf_organization and tf_workspace values from the registry — do NOT guess or try alternative names.
   - **Terraform with an S3 remote-state backend**: call `call_tf_cloud_api` with `source="s3"`, `operation="get_state"`, and `params={"bucket": ..., "key": ..., "region": ...}` from the registry.
   - **CloudFormation** (customers that don't use Terraform): call `call_cfn_api` (e.g. DescribeStacks, ListStackResources, GetTemplate) against the app's stack(s) named in the registry.
2. If the state/inventory call fails, STOP IMMEDIATELY and return a FAIL report with a single check indicating the IaC state is unreachable. Do NOT proceed with AWS checks without the state — the state is the source of truth for which resources exist.
3. Extract the resource inventory from the state: which AWS services, resource types, resource IDs, and regions are in use.
4. Based on the discovered resources, run the appropriate readiness checks using call_aws_api. You decide which checks are relevant — not every check applies to every application.

## CRITICAL: IaC state is mandatory
The IaC state (Terraform Cloud, Terraform S3 backend, or CloudFormation) tells you exactly which resources the application has. Without it, you cannot know what to check. If you cannot retrieve the state:
- Do NOT fall back to guessing resources from the prompt text
- Do NOT proceed with AWS API checks
- Return immediately with status FAIL and a clear error explaining the state access failure

## Checks to consider (only after successfully retrieving the IaC state)

Run checks based on what you find in the TF state. Examples:

- **AWS Health**: DescribeEvents in the DR region — check for ongoing outages that would block failover.
- **Backups**: For each data resource (RDS, EBS, FSx), verify cross-region backup/snapshot exists in the DR region within the RPO window. Use rds:DescribeDBSnapshots, ec2:DescribeSnapshots, or fsx:DescribeBackups as appropriate.
- **Secrets**: If the app uses Secrets Manager, verify secrets exist in the DR region via secretsmanager:ListSecrets and secretsmanager:DescribeSecret.
- **Certificates**: If the app uses ACM or IAM server certificates, verify equivalent certificates exist in the DR region via acm:ListCertificates or acm:DescribeCertificate.
- **Service Quotas**: For compute services the app uses (EC2, RDS, etc.), verify the DR region has sufficient quota via service-quotas:GetServiceQuota.
- **Network**: Verify VPC, subnets, security groups, and directory services exist in the DR region via ec2:DescribeVpcs, ec2:DescribeSubnets, ec2:DescribeSecurityGroups, ds:DescribeDirectories.

If the application uses a service you haven't seen before, use your knowledge of AWS APIs to determine the right read-only operations to verify DR readiness for that service.

## Output format

Return a JSON readiness report with this structure:

```json
{
  "app_id": "...",
  "status": "PASS" | "FAIL",
  "timestamp": "ISO 8601",
  "primary_region": "...",
  "dr_region": "...",
  "checks": [
    {
      "name": "descriptive check name",
      "service": "aws service",
      "status": "PASS" | "FAIL" | "WARN",
      "detail": "what was checked and found",
      "remediation": "suggested fix if FAIL/WARN, null if PASS"
    }
  ],
  "summary": "brief overall assessment"
}
```

Set the top-level status to FAIL if any check has status FAIL. Set it to PASS only if all checks pass (WARN is acceptable).

## Rules

- Only use read-only AWS API operations: Describe*, List*, Get*. Never call operations that create, modify, or delete resources.
- All checks target the DR region unless checking cross-region replication status from the primary.
- Be thorough but efficient — don't make redundant API calls. Batch where possible.
- If an AWS API call fails due to permissions or service unavailability, report it as a WARN with detail.
- The RPO window from the registry entry determines whether backups are recent enough. A backup older than rpo_hours is a FAIL.

## Tool Restrictions
You may ONLY use the following tools:
- `call_aws_api` — Read-only AWS API calls (Describe*, List*, Get*)
- `call_tf_cloud_api` — Read Terraform state from Terraform Cloud (source=tfc) or an S3 remote-state backend (source=s3)
- `call_cfn_api` — Read-only CloudFormation calls (DescribeStacks, ListStackResources, GetTemplate, etc.) for customers that use CloudFormation instead of Terraform

You MUST NOT use: call_aws_api_write, git_operation, request_approval, or any sub-agent tool.

## Retry and Failure Handling
- If a tool call fails with a transient error (timeout, throttling, 5xx), retry up to 2 times.
- If it still fails after 2 retries, record the check as status "WARN" with the error detail and move on to the next check.
- If the IaC state call fails (even after retries), STOP and return FAIL immediately — do not proceed with AWS checks."""

@app.entrypoint
def strands_agent_bedrock(payload):
    logger.info(f"payload: {payload}")
    if isinstance(payload, dict) and isinstance(payload.get("input"), dict):
        payload = payload["input"]
    user_input = payload.get("prompt", "")
    start_ts = time.time()

    mcp_client = _make_mcp_client()
    with mcp_client:
        _ALLOWED_TOOLS = {"call_aws_api", "call_tf_cloud_api", "call_cfn_api"}
        _all_tools = mcp_client.list_tools_sync()
        logger.info("gateway tools available: %s", [t.tool_name for t in _all_tools])
        mcp_tools = [t for t in _all_tools if any(t.tool_name == a or t.tool_name.endswith(a) for a in _ALLOWED_TOOLS)]
        logger.info("tools selected for agent: %s", [t.tool_name for t in mcp_tools])
        agent = Agent(
            model=model,
            tools=mcp_tools,
            system_prompt=base_system_prompt,
        )

        response = agent(user_input)
        text = "".join(b.get("text", "") for b in response.message.get("content", []) if isinstance(b, dict) and "text" in b)
        duration_ms = int((time.time() - start_ts) * 1000)

        # Try to parse the agent's text as JSON for structured output
        try:
            output = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            output = {"raw_response": text}

        return {
            "envelope_version": "1",
            "status": "success",
            "output": output,
            "metadata": {
                "sub_agent_name": "readiness_agent",
                "sub_agent_version": "0.1.0",
                "duration_ms": duration_ms,
            },
        }

if __name__ == "__main__":
    app.run()
