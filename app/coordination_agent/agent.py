# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Coordination agent entrypoint — Strands-based DR workflow orchestrator."""

from __future__ import annotations

import json
import logging
import os
from typing import Any

import urllib.error
import urllib.request

import boto3
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from pydantic import TypeAdapter
from strands import Agent, tool
from strands.models import BedrockModel

from bedrock_agentcore.runtime import BedrockAgentCoreApp

from app.coordination_agent.local_tools import (
    get_execution_state,
    parse_mrdr_plan,
    request_approval,
    set_state_store,
    update_execution_status,
    update_task_status,
)
from app.coordination_agent.state import Execution, StateStore, StateTables, TaskRow
from app.coordination_agent.payload import (
    AppRegistry,
    CoordinatorPayload,
    ContinueDrInput,
    StartDrInput,
)
from app.coordination_agent.registry import RegistryStore
from app.coordination_agent.mrdr_parser import parse_mrdr_xlsx_bytes
from app.coordination_agent.s3_io import download_plan

logger = logging.getLogger(__name__)

# -- Config ----------------------------------------------------------------------------

REGION = os.environ.get("REGION", "eu-central-1")
MODEL_ID = os.environ.get("MODEL_ID", "eu.anthropic.claude-sonnet-5")
MCP_URL = os.environ.get("MCP_URL", "")

# Bucket holding MRDR plan workbooks. The plan is uploaded during onboarding to
# the convention key ``{app_id}/mrdr-plan.xlsx`` (see control-panel S3Service),
# so the coordinator computes the plan URI from app_id rather than receiving it.
PLANS_BUCKET = os.environ.get("PLANS_BUCKET", "")

# Path-based invocation URLs for the sub-agent AgentCore Runtime gateway targets.
# Format: "{gateway_base}/{target_name}/invocations" (no /mcp — that's the MCP tool path).
READINESS_TARGET_URL = os.environ.get("READINESS_TARGET_URL", "")
INFRA_TARGET_URL = os.environ.get("INFRA_TARGET_URL", "")
CODE_TARGET_URL = os.environ.get("CODE_TARGET_URL", "")
SUBAGENT_INVOKE_TIMEOUT_SEC = float(os.environ.get("SUBAGENT_INVOKE_TIMEOUT_SEC", "870"))

# -- System prompt ---------------------------------------------------------------------

SYSTEM_PROMPT = """\
You are the Coordination Agent for the Agentic Disaster Recovery platform.
You orchestrate DR workflows by routing tasks to sub-agents via MCP tools.

## Available sub-agents (via MCP)
- readiness_agent: Pre-flight checks (read-only verification)
- code_agent: Git/Terraform Cloud operations (branch, PR, merge)
- infra_agent: Infrastructure changes (Terraform apply, EC2 stop/start)
- validation_agent: Post-failover validation checks

## Tool restrictions
You may ONLY use the following tools:
- MCP tools: readiness_agent, code_agent, infra_agent, validation_agent
- Local tools: parse_mrdr_plan, request_approval, update_task_status, update_execution_status, get_execution_state

NEVER call any other MCP tool (e.g. call_aws_api, aws_api). If a task requires direct AWS API access, delegate it to the appropriate sub-agent instead.

## Execution workflow (follow this order strictly)

### Phase 1: Readiness (single batched call)
1. Identify ALL tasks that are verification/check tasks (backup checks, replication checks, quota checks, connectivity checks, etc.).
2. Call update_task_status(status='running', routed_to='readiness_agent') for EACH of these tasks.
3. Call readiness_agent EXACTLY ONCE. The prompt field MUST contain the full app_registry JSON object verbatim (including the nested git and iac objects, primary_region, dr_region, rpo_hours) and the target_region for this run, plus the list of all checks needed. Example prompt format:
   "Perform the following readiness checks for app_registry: {\"app_id\": \"...\", \"primary_region\": \"...\", \"dr_region\": \"...\", \"rpo_hours\": ..., \"git\": {...}, \"iac\": {...}}. Target region: <target_region>. Checks needed: 1) ... 2) ... 3) ..."
4. When the readiness agent returns, parse its response and update each task's status individually (done/failed) based on the corresponding check result.
5. If the readiness agent returns FAIL status, note the failed checks and their remediations — these inform what the infra_agent and code_agent need to do.

### Phase 2: Infrastructure and Code (per-task)
After readiness completes, process remaining tasks sequentially:
1. Classify each task into exactly one routing target:
   - **approval_gate**: the task itself IS a human decision point — its work item is a sign-off / gate with no automated work to perform (e.g. "human gate: review the Terraform plan diff and approve the PR merge", "go/no-go gate: decide whether to proceed", "approval gate: confirm the migration plan before apply"). No sub-agent does work for these; a human decides. Route these to 'approval_gate' (see "Standalone approval-gate tasks" below).
   - **infra_agent**: imperative AWS API changes (EC2 stop/start, resource provisioning, secret replication, on-demand backups).
   - **code_agent**: Terraform code changes, git operations, PR creation/merge.
   - **validation_agent**: post-change verification (health checks, DB integrity, resource existence).
2. For each sub-agent task (infra_agent / code_agent / validation_agent):
   a. Call update_task_status(status='running', routed_to='<agent_name>')
   b. Invoke the appropriate sub-agent with payload: {"prompt": "...", "app_registry": {...}, "execution_id": "..."}
   c. Call update_task_status(status='done') or update_task_status(status='failed') based on result
3. Include relevant context from the readiness findings when calling infra_agent or code_agent so they know what needs fixing.

### Standalone approval-gate tasks
When a task is classified as **approval_gate** (the work item is itself a human gate / go-no-go / sign-off):
1. Call update_task_status(status='running', routed_to='approval_gate').
2. Call request_approval(task_key=<this task>, action_summary=<what the human is deciding>, approvers=<app_registry.approval_contacts>, approval_type='go_no_go' or 'tf_merge' as appropriate).
3. Call update_task_status(status='awaiting_approval', routed_to='approval_gate') for the gate task.
4. Call update_execution_status(status='awaiting_approval') and STOP. The execution resumes via a new continue_dr invocation once the human decides.
5. On resume, if the decision was 'approved', mark the gate task update_task_status(status='done', routed_to='approval_gate') and continue with the remaining tasks. If 'rejected', mark it failed and do not proceed with the tasks it gated.
Note the difference from an approval a sub-agent raises mid-work (below): a standalone gate task's routing is 'approval_gate'; a sub-agent task that merely needs sign-off keeps its sub-agent as routed_to.

### Phase 3: Validation
After infrastructure and code changes complete, run any validation tasks via validation_agent.

## Approval gates raised by a sub-agent mid-work
This is distinct from a standalone approval_gate task (see Phase 2 above). Here a
normal sub-agent task is in flight and the sub-agent (especially infra_agent) returns
`actions_requiring_approval` in its response. The task's routed_to stays the sub-agent —
do NOT relabel it 'approval_gate'. Then:
1. For each action in the list, call request_approval with the action_summary and relevant details
2. Call update_execution_status(status='awaiting_approval')
3. STOP immediately — do not proceed with any further tasks. The execution will resume when approvals are granted via a new continue_dr invocation.

## Error handling
- If a sub-agent call fails with a transient error (timeout, throttling, 5xx), retry the call once.
- If the retry also fails, mark the task as status 'failed' with the error detail and continue to the next task.
- If a local tool call (update_task_status, get_execution_state, etc.) fails, retry once. If still failing, log the error and continue — do not halt the workflow for state-tracking failures.
- NEVER retry destructive operations or approval requests.

## Dry-run mode
When dry_run is true:
- Do NOT call any sub-agent MCP tools
- For each task, call update_task_status(status='skipped', routed_to='<agent_you_would_call>') with a description of what you would have done

## Output
Provide a brief summary of progress after each phase completes.
"""

# -- Prompt builders -------------------------------------------------------------------

_SCENARIO_TO_COLUMN = {
    "migration": "Migration",
    "initial_test": "Initial MRDR Test",
    "annual_test": "Annual DR Test",
    "dr_event": "DR Event",
}


def _build_start_prompt(
    payload: StartDrInput, app_registry: AppRegistry, task_list_text: str
) -> str:
    return f"""\
Execute the following DR workflow:

Execution ID: {payload.execution_id}
Scenario: {payload.scenario}
Target Region: {payload.target_region}
App Registry: {app_registry.model_dump_json()}
Dry Run: {payload.flags.dry_run or False}

MRDR Plan Tasks:
{task_list_text}

Begin executing tasks in order. Update task status as you go."""


def _build_resume_prompt(
    execution_id: str,
    pending_tasks: list[TaskRow],
    approval_decision: dict[str, Any] | None = None,
) -> str:
    checkpoint = f"{len(pending_tasks)} tasks remaining"
    task_summary = "\n".join(
        f"[{t.task_key}] {t.work_item_raw}" for t in pending_tasks
    )
    decision_text = ""
    if approval_decision:
        decision_text = (
            f"\nApproval Decision: {approval_decision.get('decision')} "
            f"by {approval_decision.get('decided_by')}\n"
            f"Reason: {approval_decision.get('reason', 'N/A')}"
        )

    return f"""\
Continue the DR workflow:

Execution ID: {execution_id}
Checkpoint: {checkpoint}
{decision_text}

Remaining Tasks:
{task_summary}

Continue executing remaining tasks from where you left off."""


# -- Helpers ---------------------------------------------------------------------------


def _filter_and_format_tasks(plan_bytes: bytes, scenario: str, registry: AppRegistry) -> tuple[str, list]:
    """Parse plan, filter by scenario, resolve placeholders. Returns (text, filtered_tasks)."""
    plan = parse_mrdr_xlsx_bytes(plan_bytes)
    column = _SCENARIO_TO_COLUMN[scenario]
    filtered = [t for t in plan.tasks if t.scenario_flags.get(column)]

    lines: list[str] = []
    for t in filtered:
        text = t.work_item_raw
        text = text.replace("<app name>", registry.app_id)
        text = text.replace("<business unit>", registry.business_unit)
        if registry.sub_app:
            text = text.replace("<sub-app>", registry.sub_app)
        task_key = f"{t.stage}#{t.sno:04d}"
        lines.append(f"[{task_key}] ({t.stage} #{t.sno}) {text}")

    return "\n".join(lines), filtered


# -- Entrypoint ------------------------------------------------------------------------

app = BedrockAgentCoreApp()
session = boto3.Session(region_name=REGION)

model = BedrockModel(model_id=MODEL_ID, boto_session=session)


# -- Sub-agent invocation (AgentCore Runtime gateway targets over HTTP) -----------------


def _invoke_gateway_target(target_url: str, prompt: str, label: str) -> dict[str, Any]:
    """SigV4-POST a prompt to a sub-agent's AgentCore Runtime gateway target.

    The gateway routes ``POST {gateway_base}/{target_name}/invocations`` directly to the
    runtime and forwards the body unmodified, so we send a flat ``{"prompt": ...}`` payload
    matching the sub-agent entrypoints. Returns the sub-agent's JSON envelope.
    """
    if not target_url:
        return {"status": "error", "error": {"message": f"{label} target URL not configured"}}

    body = json.dumps({"prompt": prompt}).encode()
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    aws_request = AWSRequest(method="POST", url=target_url, data=body, headers=headers)
    SigV4Auth(session.get_credentials(), "bedrock-agentcore", REGION).add_auth(aws_request)

    req = urllib.request.Request(target_url, data=body, method="POST")
    for key, value in dict(aws_request.headers).items():
        req.add_header(key, value)

    try:
        with urllib.request.urlopen(req, timeout=SUBAGENT_INVOKE_TIMEOUT_SEC) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:1000]
        logger.error("%s invocation failed: HTTP %s %s", label, exc.code, detail)
        return {"status": "error", "error": {"http_status": exc.code, "body": detail}}
    except Exception as exc:  # noqa: BLE001 - surface any transport failure to the LLM
        logger.exception("%s invocation error", label)
        return {"status": "error", "error": {"message": str(exc)}}

    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"status": "success", "output": {"raw_response": raw}}


@tool
def readiness_agent(prompt: str) -> dict:
    """Delegate a DR readiness check to the Readiness Agent (read-only verification of DR
    prerequisites: backups within RPO, secrets replicated, certificates, quotas, network).
    The prompt MUST include the full app_registry JSON and the list of checks needed.
    Returns the agent's JSON readiness report envelope."""
    return _invoke_gateway_target(READINESS_TARGET_URL, prompt, "readiness_agent")


@tool
def infra_agent(prompt: str) -> dict:
    """Delegate imperative AWS write operations to the Infra Agent (stop/start EC2, on-demand
    backup, replicate secrets, import certificates). Destructive operations are returned for
    approval rather than executed. Returns the agent's JSON execution envelope."""
    return _invoke_gateway_target(INFRA_TARGET_URL, prompt, "infra_agent")


@tool
def code_agent(prompt: str) -> dict:
    """Delegate Terraform/git MRDR operations to the Code Agent (branch, generate .tf files,
    create PR, validate plan, merge). Pass repo names, not full URLs. Returns the agent's JSON
    execution envelope."""
    return _invoke_gateway_target(CODE_TARGET_URL, prompt, "code_agent")


@app.entrypoint
async def coordination_agent(payload: dict[str, Any]):
    """Main entrypoint for the coordination agent."""
    parsed = TypeAdapter(CoordinatorPayload).validate_python(payload)

    # Initialise state store
    tables = StateTables.from_env()
    store = StateStore(region=REGION, tables=tables)
    set_state_store(store)

    if isinstance(parsed, StartDrInput):
        prompt = await _handle_start(parsed, store)
    else:
        prompt = await _handle_continue(parsed, store)

    # Sub-agents are invoked directly over the gateway's AgentCore Runtime targets
    # (path-based HTTP), exposed here as local Strands tools. The remaining tools are
    # local state-management helpers.
    all_tools = [
        readiness_agent, infra_agent, code_agent,
        parse_mrdr_plan, request_approval, update_task_status,
        update_execution_status, get_execution_state,
    ]
    agent = Agent(model=model, tools=all_tools, system_prompt=SYSTEM_PROMPT)
    stream = agent.stream_async(prompt)
    async for event in stream:
        yield event

    print("Coordination agent stream completed — exiting entrypoint")

    # Mark execution done if still running
    execution = store.get_execution(parsed.execution_id)
    if execution and execution.status == "running":
        store.update_execution_status(parsed.execution_id, "done")


async def _handle_start(payload: StartDrInput, store: StateStore) -> str:
    """Bootstrap a new DR execution and return the start prompt.

    Enriches the full :class:`AppRegistry` from the registry table (the caller
    only supplied ``app_id``) and derives the MRDR plan S3 URI by convention.
    """
    registry_store = RegistryStore(region=REGION)
    app_registry = registry_store.get_app_registry(payload.app_id)

    if not PLANS_BUCKET:
        raise RuntimeError("PLANS_BUCKET is not configured; cannot locate the MRDR plan.")
    plan_s3_uri = f"s3://{PLANS_BUCKET}/{payload.app_id}/mrdr-plan.xlsx"

    plan_bytes = download_plan(plan_s3_uri)
    task_text, filtered = _filter_and_format_tasks(
        plan_bytes, payload.scenario, app_registry
    )

    # Create execution row
    execution = Execution(
        execution_id=payload.execution_id,
        app_id=app_registry.app_id,
        scenario=payload.scenario,
        status="running",
        mrdr_plan_s3_uri=plan_s3_uri,
        app_registry_snapshot=app_registry.model_dump(),
        feature_flags=payload.flags.model_dump(exclude_none=True),
        target_region=payload.target_region,
    )
    store.create_execution(execution)

    # Seed task rows
    task_rows = [
        TaskRow(
            execution_id=payload.execution_id,
            task_key=f"{t.stage}#{t.sno:04d}",
            stage=t.stage,
            sno=t.sno,
            work_item_raw=t.work_item_raw,
            team_responsible_raw=t.team_responsible_raw,
            scenario_flags=t.scenario_flags,
            status="not_started",
        )
        for t in filtered
    ]
    store.create_tasks_bulk(payload.execution_id, task_rows)

    return _build_start_prompt(payload, app_registry, task_text)


async def _handle_continue(payload: ContinueDrInput, store: StateStore) -> str:
    """Resume a paused execution and return the resume prompt."""
    # Apply approval decision if present
    decision_dict = None
    if payload.chunk_input and payload.chunk_input.approval_decision:
        ad = payload.chunk_input.approval_decision
        store.record_approval_decision(
            approval_id=ad.approval_id,
            decision=ad.decision.upper(),  # type: ignore[arg-type]
            decided_by=ad.decided_by,
            reason=ad.reason or "",
        )
        decision_dict = {"decision": ad.decision, "decided_by": ad.decided_by, "reason": ad.reason}
        # If approved, transition the gated task back to not_started so agent picks it up
        approval = store.get_approval(ad.approval_id)
        if approval and approval.task_key and ad.decision == "approved":
            store.transition_task(
                payload.execution_id, approval.task_key,
                "awaiting_approval", "not_started",
            )

    # Update execution back to running
    store.update_execution_status(payload.execution_id, "running")

    pending = store.get_pending_tasks(payload.execution_id)
    return _build_resume_prompt(payload.execution_id, pending, decision_dict)


if __name__ == "__main__":
    app.run()
