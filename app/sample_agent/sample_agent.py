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
from datetime import datetime, date

from bedrock_agentcore.runtime import BedrockAgentCoreApp

from utils.streamable_http_sigv4 import streamablehttp_client_with_sigv4

logger = logging.getLogger(__name__)
region = os.environ.get("REGION", "eu-central-1")
app = BedrockAgentCoreApp()
session = boto3.Session(region_name=region)

# MCP client — connects to the AgentCore Gateway for remote tools
mcp_url = os.environ.get("MCP_URL")
mcp_client = MCPClient(lambda: streamablehttp_client_with_sigv4(
        url=mcp_url,
        credentials=session.get_credentials(),
        service="bedrock-agentcore",
        region=region,
))

model_id = "eu.anthropic.claude-sonnet-4-5-20250929-v1:0"
model = BedrockModel(
    model_id=model_id,
    boto_session=session
)

# ---------------------------------------------------------------------------
# Local tools — define new tools here as @tool decorated functions
# ---------------------------------------------------------------------------


@tool
def sample_tool(param1: str, param2: str = "") -> str:
    """A sample local tool. Replace with your own logic.

    Args:
        param1: Description of first parameter (required).
        param2: Description of second parameter (optional).

    Returns:
        JSON string with the result.
    """
    try:
        result = {"message": f"Processed: {param1}", "param2": param2}
        return json.dumps(result)
    except Exception as e:
        return json.dumps({"error": f"{type(e).__name__}: {str(e)}"})


# ---------------------------------------------------------------------------
# System prompt
# ---------------------------------------------------------------------------

base_system_prompt = """You are a sample agent. Replace this prompt with your agent's instructions.

## Available Tools
- `sample_tool` — A local placeholder tool. Replace with your own.
- `call_aws_api` — (remote, via MCP) Read-only AWS API calls (Describe*, List*, Get*)

## Retry and Failure Handling
- If a tool call fails with a transient error (timeout, throttling, 5xx), retry up to 2 times.
- If it still fails after 2 retries, record the check as status "WARN" with the error detail and move on."""

# ---------------------------------------------------------------------------
# Agent entrypoint
# ---------------------------------------------------------------------------


@app.entrypoint
def strands_agent_bedrock(payload):
    logger.info(f"payload: {payload}")
    user_input = payload.get("prompt", "")
    start_ts = time.time()

    with mcp_client:
        # Remote tools from MCP Gateway — filter to only what this agent needs
        _ALLOWED_REMOTE_TOOLS = {"call_aws_api"}
        mcp_tools = [t for t in mcp_client.list_tools_sync() if t.tool_name in _ALLOWED_REMOTE_TOOLS]

        # Combine remote tools + local tools
        all_tools = mcp_tools + [sample_tool]

        agent = Agent(
            model=model,
            tools=all_tools,
            system_prompt=base_system_prompt,
        )

        response = agent(user_input)
        text = response.message['content'][0]['text']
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
                "sub_agent_name": "sample_agent",
                "sub_agent_version": "0.1.0",
                "duration_ms": duration_ms,
            },
        }


if __name__ == "__main__":
    app.run()
