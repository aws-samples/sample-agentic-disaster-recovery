# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Recording sub-agent stubs and the routing trace."""

from __future__ import annotations

import json

from app.coordination_agent.eval.recorder import Recorder


def test_stub_tool_names_and_descriptions() -> None:
    rec = Recorder()
    tools = rec.build_sub_agent_tools()
    names = {t.tool_name for t in tools}
    assert names == {"readiness_agent", "code_agent", "infra_agent", "validation_agent"}
    for t in tools:
        assert t.tool_spec["description"]  # non-empty charter description


def test_stub_records_invocation_and_returns_envelope() -> None:
    rec = Recorder()
    tools = {t.tool_name: t for t in rec.build_sub_agent_tools()}

    out = tools["readiness_agent"]("Perform checks for [Pre-requisite#0001] and [Pre-requisite#0002]")
    envelope = json.loads(out)
    assert envelope["status"] == "success"
    assert envelope["metadata"]["sub_agent_name"] == "readiness_agent"

    assert len(rec.trace.invocations) == 1
    inv = rec.trace.invocations[0]
    assert inv.agent == "readiness_agent"
    assert inv.task_keys == ["Pre-requisite#0001", "Pre-requisite#0002"]


def test_invocation_order_preserved_across_agents() -> None:
    rec = Recorder()
    tools = {t.tool_name: t for t in rec.build_sub_agent_tools()}
    tools["readiness_agent"]("[P#0001]")
    tools["infra_agent"]("[MRDR#0001]")
    tools["code_agent"]("[MRDR#0002]")
    assert rec.trace.invocation_order() == ["readiness_agent", "infra_agent", "code_agent"]


def test_routed_agent_for_uses_first_routing_update() -> None:
    rec = Recorder()
    # dispatch then terminal update — routing decision comes from dispatch.
    rec.record_status_update("MRDR#0001", "running", "infra_agent")
    rec.record_status_update("MRDR#0001", "done", "infra_agent")
    assert rec.trace.routed_agent_for("MRDR#0001") == "infra_agent"
    assert rec.trace.routed_agent_for("MRDR#9999") is None


def test_approval_requests_recorded_but_not_used_for_routing() -> None:
    rec = Recorder()
    # An infra task is routed to infra_agent AND raises an approval.
    rec.record_status_update("MRDR#0001", "running", "infra_agent")
    rec.record_approval_request("MRDR#0001", "destructive_action", "stop primary EC2")
    # Routing credit stays with the dispatch decision, not the approval.
    assert rec.trace.routed_agent_for("MRDR#0001") == "infra_agent"
    assert len(rec.trace.approval_requests) == 1
    ar = rec.trace.approval_requests[0]
    assert ar.task_key == "MRDR#0001"
    assert ar.action_type == "destructive_action"
