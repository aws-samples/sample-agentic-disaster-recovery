# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Recording sub-agent stubs and the routing trace they populate.

The coordinator decides routing two ways, both of which we capture:

1. It calls ``update_task_status(task_key=..., routed_to=<agent>)`` for every
   task — the *declared* routing.
2. It invokes the sub-agent tools (``readiness_agent`` etc.) — the *observed*
   invocations, which also give us call ordering.

For the eval we replace the real MCP sub-agent tools with stubs that record each
invocation and return a canned success envelope, so the LLM's orchestration runs
to completion without any live gateway, Lambda, or AWS side effects. The stubs'
tool *names and signatures* match what the coordinator expects
(``readiness_agent``, ``code_agent``, ``infra_agent``, ``validation_agent`` each
taking a ``prompt`` string), so the model sees the same tool surface as in
production.
"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, Field
from strands import tool

_SUB_AGENT_NAMES = ("readiness_agent", "code_agent", "infra_agent", "validation_agent")

# Task keys look like "MRDR#0003"; sub-agent prompts embed them so we can attribute
# an invocation to the task(s) it covers.
_TASK_KEY_RE = re.compile(r"[A-Za-z][\w-]*#\d{3,4}")


class SubAgentInvocation(BaseModel):
    """One recorded sub-agent tool call."""

    order: int = Field(..., description="0-based invocation order across all sub-agents.")
    agent: str = Field(..., description="Sub-agent tool name that was called.")
    prompt: str = Field(..., description="The prompt the coordinator passed.")
    task_keys: list[str] = Field(
        default_factory=list,
        description="Task keys parsed out of the prompt (best-effort attribution).",
    )


class StatusUpdate(BaseModel):
    """One recorded ``update_task_status`` call (declared routing)."""

    order: int
    task_key: str
    status: str
    routed_to: str


class ApprovalRequestRecord(BaseModel):
    """One recorded ``request_approval`` call.

    Captured for observability and to drive the resume loop — NOT used for
    routing credit. A ``request_approval`` call does not by itself mean the task
    was *routed* to an approval gate (an ``infra_agent`` task can also raise an
    approval); routing is always read from ``update_task_status(routed_to=...)``.
    """

    order: int
    task_key: str
    action_type: str
    action_summary: str


class RoutingTrace(BaseModel):
    """Everything observed during one coordinator run (possibly across resumes)."""

    invocations: list[SubAgentInvocation] = Field(default_factory=list)
    status_updates: list[StatusUpdate] = Field(default_factory=list)
    approval_requests: list[ApprovalRequestRecord] = Field(default_factory=list)

    def routed_agent_for(self, task_key: str) -> str | None:
        """Return the ``routed_to`` from the last non-terminal status update for a task.

        The coordinator calls ``update_task_status`` with ``status='running',
        routed_to=<agent>`` when it dispatches a task, then again with a terminal
        status. We take the routing from the first update that names a concrete
        agent, since that is the dispatch decision.
        """
        for upd in self.status_updates:
            if upd.task_key == task_key and upd.routed_to:
                return upd.routed_to
        return None

    def invocation_order(self) -> list[str]:
        """Ordered list of sub-agent names, in the order they were invoked."""
        return [inv.agent for inv in self.invocations]


class Recorder:
    """Owns a :class:`RoutingTrace` and mints recording tools that write to it."""

    def __init__(self) -> None:
        self.trace = RoutingTrace()
        self._invocation_counter = 0
        self._status_counter = 0
        self._approval_counter = 0

    def build_sub_agent_tools(self) -> list[Any]:
        """Return four recording ``@tool`` stubs, one per sub-agent.

        Each has the exact tool name the coordinator's system prompt references
        and returns the standard success envelope so the LLM proceeds normally.
        """
        return [self._make_stub(name) for name in _SUB_AGENT_NAMES]

    def record_status_update(self, task_key: str, status: str, routed_to: str) -> None:
        """Called by the eval's instrumented ``update_task_status`` wrapper."""
        self.trace.status_updates.append(
            StatusUpdate(
                order=self._status_counter,
                task_key=task_key,
                status=status,
                routed_to=routed_to or "",
            )
        )
        self._status_counter += 1

    def record_approval_request(self, task_key: str, action_type: str, action_summary: str) -> None:
        """Called by the eval's instrumented ``request_approval`` wrapper.

        Observability only — routing credit is never derived from this.
        """
        self.trace.approval_requests.append(
            ApprovalRequestRecord(
                order=self._approval_counter,
                task_key=task_key or "",
                action_type=action_type or "",
                action_summary=action_summary or "",
            )
        )
        self._approval_counter += 1

    # -- internals --------------------------------------------------------------------

    def _make_stub(self, agent_name: str):
        recorder = self

        @tool(name=agent_name)
        def _stub(prompt: str) -> str:
            recorder._record_invocation(agent_name, prompt)
            return json.dumps(_success_envelope(agent_name))

        # Give the stub a docstring-derived description matching the real sub-agent
        # so the model's tool-selection prompt is unchanged.
        _stub.tool_spec["description"] = _DESCRIPTIONS[agent_name]
        return _stub

    def _record_invocation(self, agent_name: str, prompt: str) -> None:
        task_keys = _TASK_KEY_RE.findall(prompt or "")
        self.trace.invocations.append(
            SubAgentInvocation(
                order=self._invocation_counter,
                agent=agent_name,
                prompt=prompt or "",
                task_keys=task_keys,
            )
        )
        self._invocation_counter += 1


_DESCRIPTIONS = {
    "readiness_agent": "Pre-flight checks (read-only verification): backups within RPO, secrets replicated, certs available, quotas, network config.",
    "code_agent": "Git/Terraform Cloud operations: clone, branch, generate MRDR TF files, commit, create PR, validate plan, merge to apply.",
    "infra_agent": "Write AWS API operations: stop/start EC2, replicate secrets, import certs, trigger on-demand backups. All require approval gates.",
    "validation_agent": "Post-deployment verification: verify DR resources, HTTP health checks, DB integrity, FSx restore, connectivity.",
}


def _success_envelope(agent_name: str) -> dict[str, Any]:
    """Standard sub-agent success envelope (see CLAUDE.md conventions)."""
    return {
        "envelope_version": "1",
        "status": "success",
        "output": {"raw_response": f"{agent_name} completed (eval stub)"},
        "metadata": {
            "sub_agent_name": agent_name,
            "sub_agent_version": "eval-stub",
            "duration_ms": 0,
        },
    }


__all__ = [
    "ApprovalRequestRecord",
    "Recorder",
    "RoutingTrace",
    "StatusUpdate",
    "SubAgentInvocation",
]
