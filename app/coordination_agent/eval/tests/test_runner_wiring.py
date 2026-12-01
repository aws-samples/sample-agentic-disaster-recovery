# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Runner wiring: moto env, real-store bootstrap, and instrumented status tool.

These exercise everything the eval runner does *except* the live Bedrock agent
loop — the seams most likely to break silently. The LLM loop itself is validated
by the manual CLI run (``python -m app.coordination_agent.eval.run_eval``).
"""

from __future__ import annotations

import os

from app.coordination_agent.eval.corpus_loader import cases_by_name
from app.coordination_agent.eval.recorder import Recorder
from app.coordination_agent.eval.runner import (
    EvalEnvironment,
    _apply_decisions_and_build_prompt,
    _bootstrap_start,
    _instrument_approval_tool,
    _instrument_status_tool,
    _build_app_registry,
    _PLANS_BUCKET,
    _TABLES,
    _REGION,
)


def test_env_sets_and_restores_endpoint_vars() -> None:
    before = os.environ.get("AWS_ENDPOINT_URL_DYNAMODB")
    with EvalEnvironment() as env:
        assert os.environ["AWS_ENDPOINT_URL_DYNAMODB"] == env.endpoint_url
        assert os.environ["AWS_ENDPOINT_URL_S3"] == env.endpoint_url
        # Bedrock must NOT be redirected.
        assert "AWS_ENDPOINT_URL_BEDROCK_RUNTIME" not in os.environ
    assert os.environ.get("AWS_ENDPOINT_URL_DYNAMODB") == before


def test_bootstrap_seeds_tasks_and_builds_prompt() -> None:
    from app.coordination_agent import agent as coord
    from app.coordination_agent import local_tools
    from app.coordination_agent.payload import CoordinatorFlagsInput, StartDrInput
    from app.coordination_agent.state import StateStore, StateTables

    case = cases_by_name()["canonical_failover"]
    with EvalEnvironment() as env:
        plan_key = "inputs/canonical.xlsx"
        env.s3_client.put_object(Bucket=_PLANS_BUCKET, Key=plan_key, Body=case.plan_bytes)
        store = StateStore(region=_REGION, tables=StateTables(**_TABLES), ddb_resource=env.ddb_resource)
        local_tools.set_state_store(store)

        start_input = StartDrInput(
            command="start_dr",
            execution_id="eval-wire-1",
            app_registry=_build_app_registry(case),
            scenario="dr_event",
            plan_s3_uri=f"s3://{_PLANS_BUCKET}/{plan_key}",
            flags=CoordinatorFlagsInput(dry_run=False),
        )
        prompt = _bootstrap_start(coord, start_input, store, env.s3_client)

        # Seeded task rows equal the dr_event ground-truth task keys.
        pending = store.get_pending_tasks("eval-wire-1")
        seeded_keys = {t.task_key for t in pending}
        expected_keys = {e["task_key"] for e in case.ground_truth("dr_event")}
        assert seeded_keys == expected_keys

        # Placeholder resolved in the prompt (registry.app_id == "evalapp").
        assert "evalapp" in prompt
        assert "<app name>" not in prompt


def test_instrumented_status_tool_records_and_persists() -> None:
    from app.coordination_agent import local_tools
    from app.coordination_agent.payload import CoordinatorFlagsInput, StartDrInput
    from app.coordination_agent.state import StateStore, StateTables
    from app.coordination_agent import agent as coord

    case = cases_by_name()["canonical_failover"]
    recorder = Recorder()
    with EvalEnvironment() as env:
        plan_key = "inputs/c.xlsx"
        env.s3_client.put_object(Bucket=_PLANS_BUCKET, Key=plan_key, Body=case.plan_bytes)
        store = StateStore(region=_REGION, tables=StateTables(**_TABLES), ddb_resource=env.ddb_resource)
        local_tools.set_state_store(store)
        start_input = StartDrInput(
            command="start_dr", execution_id="eval-wire-2",
            app_registry=_build_app_registry(case), scenario="dr_event",
            plan_s3_uri=f"s3://{_PLANS_BUCKET}/{plan_key}",
            flags=CoordinatorFlagsInput(),
        )
        _bootstrap_start(coord, start_input, store, env.s3_client)

        tool = _instrument_status_tool(recorder)
        result = tool("eval-wire-2", "Pre-requisite#0001", "running", "readiness_agent")

        # Recorded in the trace...
        assert recorder.trace.routed_agent_for("Pre-requisite#0001") == "readiness_agent"
        # ...and actually transitioned in the moto-backed store.
        assert result["transitioned"] is True
        task = store.get_task("eval-wire-2", "Pre-requisite#0001")
        assert task.status == "running"
        assert task.routed_to == "readiness_agent"


def test_approval_gate_continue_cycle_reactivates_gated_task() -> None:
    """The full auto-approve/resume seam: a gated task is reachable after continue.

    Simulates what the coordinator does at a gate (raise approval, pause), then
    exercises the harness's resume path directly — without the LLM — and asserts
    the gated task is re-activated and reappears in the resume prompt so a live
    run could route it.
    """
    from app.coordination_agent import agent as coord
    from app.coordination_agent import local_tools
    from app.coordination_agent.payload import (
        ApprovalDecision, CoordinatorFlagsInput, StartDrInput,
    )
    from app.coordination_agent.state import StateStore, StateTables

    case = cases_by_name()["canonical_failover"]
    recorder = Recorder()
    with EvalEnvironment() as env:
        plan_key = "inputs/g.xlsx"
        env.s3_client.put_object(Bucket=_PLANS_BUCKET, Key=plan_key, Body=case.plan_bytes)
        store = StateStore(region=_REGION, tables=StateTables(**_TABLES), ddb_resource=env.ddb_resource)
        local_tools.set_state_store(store)
        start_input = StartDrInput(
            command="start_dr", execution_id="eval-gate-1",
            app_registry=_build_app_registry(case), scenario="dr_event",
            plan_s3_uri=f"s3://{_PLANS_BUCKET}/{plan_key}",
            flags=CoordinatorFlagsInput(),
        )
        _bootstrap_start(coord, start_input, store, env.s3_client)

        # Simulate the coordinator hitting the gate: move the gated task to
        # awaiting_approval and raise an approval via the instrumented tool.
        store.transition_task("eval-gate-1", "MRDR#0004", "not_started", "awaiting_approval")
        approval_tool = _instrument_approval_tool(recorder)
        out = approval_tool("eval-gate-1", "MRDR#0004", "review plan diff",
                            ["app-owner@example.com"], "tf_merge")
        approval_id = out["approval_id"]

        # Execution is now paused, approval recorded for observability.
        assert store.get_execution("eval-gate-1").status == "awaiting_approval"
        assert store.list_pending_approvals("eval-gate-1")[0].approval_id == approval_id
        assert recorder.trace.approval_requests[0].task_key == "MRDR#0004"

        # Harness grants it and builds the resume prompt.
        decision = ApprovalDecision(approval_id=approval_id, decision="approved",
                                    decided_by="eval-harness", reason="auto")
        prompt = _apply_decisions_and_build_prompt(coord, store, "eval-gate-1", [decision])

        # Gated task reactivated → back to not_started and present in the prompt,
        # execution running again, approval marked APPROVED.
        assert store.get_task("eval-gate-1", "MRDR#0004").status == "not_started"
        assert "MRDR#0004" in prompt
        assert store.get_execution("eval-gate-1").status == "running"
        assert store.get_approval(approval_id).status == "APPROVED"
