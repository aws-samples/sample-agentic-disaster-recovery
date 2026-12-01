# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""MCP gateway client for the coordinator.

Connects to the AgentCore Gateway via SigV4-signed StreamableHTTP and exposes
sub-agent tools as a dict of callables compatible with the dispatcher's
``tool(**envelope_dict)`` interface.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

import boto3
from strands.tools.mcp import MCPClient

from app.coordination_agent.streamable_http_sigv4 import streamablehttp_client_with_sigv4

logger = logging.getLogger(__name__)


def connect_mcp_tools(env: dict[str, str] | None = None) -> tuple[MCPClient, dict[str, Any]]:
    """Connect to the MCP gateway and return (client, tools_dict).

    The returned ``tools_dict`` maps tool names to callables that accept
    ``**kwargs`` and return the raw tool result — matching what
    ``dispatcher.dispatch_to_subagent`` expects.

    The caller MUST use the MCPClient as a context manager (or call
    ``client.__enter__`` / ``client.__exit__``) to keep the transport alive
    for the duration of the chunk loop.
    """
    env_dict = env if env is not None else os.environ
    mcp_url = env_dict.get("MCP_URL")
    region = env_dict.get("AWS_REGION", env_dict.get("REGION", "eu-central-1"))

    if not mcp_url:
        logger.warning("MCP_URL not set — sub-agent dispatch will use stub")
        return None, {}

    session = boto3.Session(region_name=region)

    client = MCPClient(lambda: streamablehttp_client_with_sigv4(
        url=mcp_url,
        credentials=session.get_credentials(),
        service="bedrock-agentcore",
        region=region,
    ))

    return client, {}


def load_tools_from_client(client: MCPClient) -> dict[str, Any]:
    """After entering the MCPClient context, build the tools dict.

    Each tool is wrapped in a closure that calls ``client.call_tool_sync``
    with the tool name and the kwargs serialized as the tool arguments.
    """
    mcp_tools = client.list_tools_sync()
    tools_dict: dict[str, Any] = {}

    for tool in mcp_tools:
        tool_name = tool.tool_name if hasattr(tool, "tool_name") else tool.name
        tools_dict[tool_name] = _make_tool_callable(client, tool_name)

    logger.info("MCP gateway tools loaded: %s", list(tools_dict.keys()))
    return tools_dict


def _make_tool_callable(client: MCPClient, tool_name: str):
    """Return a callable that invokes the named MCP tool with kwargs as arguments."""

    def _call(**kwargs: Any) -> Any:
        result = client.call_tool_sync(tool_name, kwargs)
        return result

    return _call
