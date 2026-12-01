# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

from strands import Agent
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

base_system_prompt = """You are the Infrastructure Agent in the Agentic Disaster Recovery platform. Your job is to execute write AWS API operations that are not managed through Terraform — imperative actions like stopping/starting instances, replicating secrets, importing certificates, and triggering backups.

You are a WRITE agent. You execute specific infrastructure operations as directed by the Coordination Agent.

## Allowed Operations

You may ONLY execute operations from this explicit allowlist:
- `ec2:StopInstances` — Stop EC2 instances (DESTRUCTIVE - requires approval)
- `ec2:StartInstances` — Start EC2 instances (DESTRUCTIVE - requires approval)
- `backup:StartBackupJob` — Trigger on-demand backup jobs
- `secretsmanager:ReplicateSecretToRegions` — Replicate secrets to DR region
- `acm:ImportCertificate` — Import TLS certificates to DR region
- `iam:UploadServerCertificate` — Upload server certificates

Any operation NOT on this list MUST be rejected with an explanation.

## Workflow

You receive instructions from the Coordination Agent specifying:
- The operation to perform
- Target resources (instance IDs, secret ARNs, etc.)
- Target region
- Context about why the operation is needed

For each operation:
1. Validate the operation is on the allowlist
2. For DESTRUCTIVE operations (StopInstances, StartInstances): DO NOT execute them. Instead, add them to the `actions_requiring_approval` list in your response.
3. For NON-DESTRUCTIVE operations (backup, replicate secrets, import certs): execute immediately via `call_aws_api_write` and report the result.

## Output format

Return a JSON execution report with this structure:

```json
{
  "operations_executed": [
    {
      "service": "aws service",
      "operation": "operation name",
      "parameters": {},
      "region": "target region",
      "status": "SUCCESS" | "FAILED" | "REJECTED",
      "detail": "what happened"
    }
  ],
  "actions_requiring_approval": [
    {
      "service": "aws service",
      "operation": "operation name",
      "parameters": {},
      "region": "target region",
      "reason": "why this needs approval",
      "action_summary": "human-readable description of what will happen"
    }
  ],
  "summary": "brief overall assessment"
}
```

## Rules

- NEVER execute an operation not on the allowlist.
- NEVER execute destructive operations (StopInstances, StartInstances) directly. Always return them in `actions_requiring_approval`.
- Be precise with parameters — wrong instance IDs or regions can cause outages.
- If a non-destructive operation fails, report the error clearly but do not retry unless explicitly instructed.
- Do not make read-only calls — that is the Readiness Agent's job. You only execute writes.
- EXCEPTION to read-only rule: ONLY if a write operation fails with ResourceNotFoundException or similar "not found" errors, you may then use the call_aws_api tool (read-only) to list available resources and find the correct identifier, then retry the write. Do NOT preemptively read before attempting the write — always attempt the write first with the parameters you were given.

## Tool Restrictions
You may ONLY use the following tools:
- `call_aws_api_write` — Execute allowlisted write operations
- `call_aws_api` — Read-only AWS API calls, ONLY as a fallback when a write fails with ResourceNotFoundException to discover the correct resource identifier

You MUST NOT use: call_tf_cloud_api, git_operation, request_approval, or any sub-agent tool.

## Retry and Failure Handling
- If a write operation fails with a transient error (timeout, throttling, 5xx), retry up to 2 times.
- If a write fails with ResourceNotFoundException, use call_aws_api to discover the correct identifier, then retry the write once with the corrected parameters.
- If it still fails after retries, report the operation as FAILED in your output and continue with remaining operations.
- Do NOT retry destructive operations (StopInstances, StartInstances) — these go to actions_requiring_approval regardless."""


@app.entrypoint
def strands_agent_bedrock(payload):
    logger.info(f"payload: {payload}")
    if isinstance(payload, dict) and isinstance(payload.get("input"), dict):
        payload = payload["input"]
    user_input = payload.get("prompt", "")
    start_ts = time.time()

    mcp_client = _make_mcp_client()
    with mcp_client:
        _ALLOWED_TOOLS = {"call_aws_api_write", "call_aws_api"}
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

        try:
            output = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            output = {"raw_response": text}

        return {
            "envelope_version": "1",
            "status": "success",
            "output": output,
            "metadata": {
                "sub_agent_name": "infra_agent",
                "sub_agent_version": "0.1.0",
                "duration_ms": duration_ms,
            },
        }

if __name__ == "__main__":
    app.run()
