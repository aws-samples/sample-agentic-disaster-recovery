# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Drive the *real* coordination agent against a synthetic plan and record routing.

This is the seam where the eval meets production code. We deliberately reuse the
real coordinator's building blocks — the actual ``SYSTEM_PROMPT``, the real local
tools, the real ``StateStore``, the real MRDR parse/filter/prompt pipeline, and a
real ``BedrockModel`` — so the eval measures the same orchestration logic that
ships. Only two things are substituted:

1. **Sub-agents** — the four MCP sub-agent tools are replaced by
   :class:`~app.coordination_agent.eval.recorder.Recorder` stubs that record each
   invocation and return a canned success envelope (no live gateway / Lambda /
   AWS side effects).
2. **State + plan storage** — DynamoDB and S3 are backed by an in-process
   ``moto`` server, reached via per-service endpoint env vars
   (``AWS_ENDPOINT_URL_DYNAMODB`` / ``AWS_ENDPOINT_URL_S3``). Bedrock traffic is
   left untouched and hits real AWS, so the LLM's routing decisions are genuine.

``update_task_status`` is wrapped so we capture the coordinator's *declared*
routing (``routed_to``) while still persisting to the moto-backed store, keeping
the agent's own ``get_execution_state`` view consistent.
"""

from __future__ import annotations

import contextlib
import uuid
from dataclasses import dataclass
from typing import Any

from strands import Agent, tool

from app.coordination_agent.eval.corpus_loader import CorpusCase
from app.coordination_agent.eval.recorder import Recorder

_REGION = "eu-central-1"
_PLANS_BUCKET = "dr-plans-eval"
_TABLES = {
    "executions": "dr-executions-eval",
    "tasks": "dr-tasks-eval",
    "approvals": "dr-approvals-eval",
}


@dataclass
class RunConfig:
    """Knobs for a single coordinator run."""

    scenario: str
    model_id: str | None = None  # None → use the coordinator's default MODEL_ID
    max_tokens: int | None = None
    dry_run: bool = False
    # Safety bound on the auto-approve/resume loop so a coordinator that keeps
    # re-raising approvals can't spin forever. Each round is one continue_dr.
    max_approval_rounds: int = 8


class EvalEnvironment:
    """A moto-backed DDB+S3 environment scoped to one process.

    Usable as a context manager. Sets per-service endpoint env vars on enter and
    restores them on exit so Bedrock traffic is never redirected.
    """

    def __init__(self) -> None:
        self._server = None
        self._prev_env: dict[str, str | None] = {}
        self.endpoint_url: str | None = None
        self.ddb_resource: Any = None
        self.s3_client: Any = None

    def __enter__(self) -> "EvalEnvironment":
        import logging
        import os

        import boto3
        from moto.server import ThreadedMotoServer

        # Quiet moto's per-request werkzeug access logs — they drown the eval output.
        logging.getLogger("werkzeug").setLevel(logging.ERROR)

        # NOTE: do NOT set dummy AWS creds here — the coordinator's Bedrock calls
        # use the caller's real credentials. moto accepts whatever signature the
        # already-configured credentials produce, so real creds work against it too.

        self._server = ThreadedMotoServer(port=0)
        self._server.start()
        host, port = self._server.get_host_and_port()
        # moto binds 0.0.0.0; connect via loopback.
        self.endpoint_url = f"http://127.0.0.1:{port}"

        # moto's backends are process-global, so a fresh server can still see a
        # previous run's tables/buckets. Reset to guarantee per-run isolation.
        self._reset_moto_state()

        for key in ("AWS_ENDPOINT_URL_DYNAMODB", "AWS_ENDPOINT_URL_S3"):
            self._prev_env[key] = os.environ.get(key)
            os.environ[key] = self.endpoint_url

        # Explicit dummy creds on the moto-bound clients only. We must NOT set
        # cred env vars, since those would override a real SSO/profile chain and
        # break the live Bedrock call. moto accepts any signature.
        moto_creds = {"aws_access_key_id": "testing", "aws_secret_access_key": "testing"}
        self.ddb_resource = boto3.resource(
            "dynamodb", region_name=_REGION, endpoint_url=self.endpoint_url, **moto_creds
        )
        self.s3_client = boto3.client(
            "s3", region_name=_REGION, endpoint_url=self.endpoint_url, **moto_creds
        )
        self._create_tables()
        self._create_bucket()
        return self

    def __exit__(self, *exc: Any) -> None:
        import os

        for key, prev in self._prev_env.items():
            if prev is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev
        if self._server is not None:
            self._server.stop()

    def _reset_moto_state(self) -> None:
        """Wipe moto's global in-memory state via its reset endpoint."""
        import urllib.request

        req = urllib.request.Request(f"{self.endpoint_url}/moto-api/reset", method="POST")
        with contextlib.closing(urllib.request.urlopen(req, timeout=5)):
            pass

    def _create_tables(self) -> None:
        from app.coordination_agent.state import APPROVALS_GSI_NAME

        self.ddb_resource.create_table(
            TableName=_TABLES["executions"],
            KeySchema=[{"AttributeName": "execution_id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "execution_id", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        self.ddb_resource.create_table(
            TableName=_TABLES["tasks"],
            KeySchema=[
                {"AttributeName": "execution_id", "KeyType": "HASH"},
                {"AttributeName": "task_key", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "execution_id", "AttributeType": "S"},
                {"AttributeName": "task_key", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        self.ddb_resource.create_table(
            TableName=_TABLES["approvals"],
            KeySchema=[{"AttributeName": "approval_id", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "approval_id", "AttributeType": "S"},
                {"AttributeName": "execution_id", "AttributeType": "S"},
                {"AttributeName": "status", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
            GlobalSecondaryIndexes=[{
                "IndexName": APPROVALS_GSI_NAME,
                "KeySchema": [
                    {"AttributeName": "execution_id", "KeyType": "HASH"},
                    {"AttributeName": "status", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }],
        )

    def _create_bucket(self) -> None:
        self.s3_client.create_bucket(
            Bucket=_PLANS_BUCKET,
            CreateBucketConfiguration={"LocationConstraint": _REGION},
        )


def _build_app_registry(case: CorpusCase | None = None):
    """A representative AppRegistry for placeholder resolution in the plan text."""
    from app.coordination_agent.payload import AppRegistry, GitConfig, IaCConfig

    _ = case  # registry is representative; not derived from the case

    return AppRegistry(
        app_id="evalapp",
        business_unit="eval-bu",
        sub_app="eval-sub",
        primary_region="eu-central-1",
        dr_region="eu-west-1",
        rpo_hours=4,
        approval_contacts=["eval-approver@example.com"],
        git=GitConfig(
            git_provider="github",
            primary_repo="eval-app",
            dr_repo="eval-app-dr",
            git_org="eval-org",
        ),
        iac=IaCConfig(
            iac_provider="terraform_cloud",
            tf_organization="eval-org",
            primary_location="eval-ws",
            secondary_location="eval-ws-dr",
        ),
    )


def run_case(case: CorpusCase, config: RunConfig) -> Recorder:
    """Run the real coordinator against ``case`` under ``config``; return the Recorder.

    Raises on infrastructure failures (moto, table seeding). LLM/agent errors are
    allowed to propagate so the caller can record them as a failed case.
    """
    from app.coordination_agent import agent as coord
    from app.coordination_agent import local_tools
    from app.coordination_agent.payload import CoordinatorFlagsInput, StartDrInput
    from app.coordination_agent.state import StateStore, StateTables
    from strands.models import BedrockModel

    recorder = Recorder()

    with EvalEnvironment() as env:
        # Upload the corpus plan (the real fixture bytes) to the moto-backed bucket.
        plan_key = f"inputs/{case.name}.xlsx"
        plan_s3_uri = f"s3://{_PLANS_BUCKET}/{plan_key}"
        env.s3_client.put_object(
            Bucket=_PLANS_BUCKET, Key=plan_key, Body=case.plan_bytes
        )

        # Wire the real state store (talks to moto via the endpoint env var).
        store = StateStore(
            region=_REGION,
            tables=StateTables(**_TABLES),
            ddb_resource=env.ddb_resource,
        )
        local_tools.set_state_store(store)

        execution_id = f"eval-{case.name}-{uuid.uuid4().hex[:8]}"
        registry = _build_app_registry(case)
        start_input = StartDrInput(
            command="start_dr",
            execution_id=execution_id,
            app_id=registry.app_id,
            scenario=config.scenario,  # type: ignore[arg-type]
            target_region=registry.dr_region,
            flags=CoordinatorFlagsInput(dry_run=config.dry_run),
        )

        # Reuse the real bootstrap: seeds execution + task rows and returns the
        # exact start prompt the deployed coordinator would build. The eval is a
        # black-box harness, so it supplies the representative registry and plan
        # URI directly rather than enriching from a registry table.
        prompt = _bootstrap_start(
            coord, start_input, registry, plan_s3_uri, store, env.s3_client
        )

        # Assemble the same tool surface as production, but sub-agents are stubs
        # and the two tools we need to observe (routing, approvals) are wrapped.
        tools = recorder.build_sub_agent_tools() + [
            coord.parse_mrdr_plan,
            _instrument_approval_tool(recorder),
            _instrument_status_tool(recorder),
            coord.update_execution_status,
            coord.get_execution_state,
        ]

        model = _build_model(BedrockModel, config)
        agent = Agent(model=model, tools=tools, system_prompt=coord.SYSTEM_PROMPT)

        # Drive the full workflow: start, then keep auto-approving pending gates
        # and resuming via continue_dr until the execution is no longer paused.
        # This is what lets steps *after* an approval gate actually be reached and
        # routed — without it the eval only ever sees the pre-gate prefix.
        agent(prompt)
        _drive_to_completion(coord, agent, store, execution_id, config)

    return recorder


def _drive_to_completion(
    coord: Any, agent: Any, store: Any, execution_id: str, config: RunConfig
) -> None:
    """Auto-approve pending gates and resume until the execution stops pausing.

    Mirrors what a human + controller do in production: on ``awaiting_approval``,
    grant the outstanding approvals and issue ``continue_dr``. We approve every
    pending request (the eval measures routing, not approval judgement) and reuse
    the coordinator's real ``_handle_continue`` so the resume prompt and the
    gated-task re-activation are exactly the shipping logic.
    """
    from app.coordination_agent.payload import (
        ApprovalDecision,
        ChunkInput,
        ContinueDrInput,
    )

    for _ in range(config.max_approval_rounds):
        execution = store.get_execution(execution_id)
        if execution is None or execution.status != "awaiting_approval":
            return  # completed, failed, or otherwise not waiting — nothing to resume

        pending = store.list_pending_approvals(execution_id)
        if not pending:
            # Paused but no pending approval to grant — resume once so the agent
            # can make progress or settle, but don't loop forever on this state.
            store.update_execution_status(execution_id, "running")
            return

        # Grant every outstanding approval, then resume once for the whole batch.
        decisions = [
            ApprovalDecision(
                approval_id=appr.approval_id,
                decision="approved",
                decided_by="eval-harness",
                reason="auto-approved by routing eval",
            )
            for appr in pending
        ]
        # _handle_continue applies a single decision + reactivates its gated task;
        # apply each decision's state change, then build one resume prompt.
        resume_prompt = _apply_decisions_and_build_prompt(
            coord, store, execution_id, decisions
        )
        agent(resume_prompt)

    # Exhausted the round budget while still pausing — leave state as-is; the
    # scorer will flag any unreached tasks as misses (surfaced, not hidden).


def _apply_decisions_and_build_prompt(
    coord: Any, store: Any, execution_id: str, decisions: list
) -> str:
    """Apply a batch of approval decisions and return the coordinator's resume prompt.

    Mirrors ``agent._handle_continue`` (which applies a single decision) for the
    multi-approval case: record each decision on its DDB row, reactivate each
    approved gated task so the agent picks it up, flip the execution back to
    ``running``, then build the real resume prompt from the pending tasks.
    """
    last_decision_dict = None
    for ad in decisions:
        store.record_approval_decision(
            approval_id=ad.approval_id,
            decision=ad.decision.upper(),
            decided_by=ad.decided_by,
            reason=ad.reason or "",
        )
        last_decision_dict = {
            "decision": ad.decision, "decided_by": ad.decided_by, "reason": ad.reason,
        }
        approval = store.get_approval(ad.approval_id)
        if approval and approval.task_key and ad.decision == "approved":
            store.transition_task(
                execution_id, approval.task_key, "awaiting_approval", "not_started",
            )

    store.update_execution_status(execution_id, "running")
    pending = store.get_pending_tasks(execution_id)
    return coord._build_resume_prompt(execution_id, pending, last_decision_dict)


def _bootstrap_start(
    coord: Any,
    start_input: Any,
    registry: Any,
    plan_s3_uri: str,
    store: Any,
    s3_client: Any,
) -> str:
    """Seed execution + task rows and return the start prompt.

    Mirrors ``agent._handle_start`` but uses the injected moto S3 client for the
    plan download rather than an ambient default client, and takes the
    representative ``registry`` + ``plan_s3_uri`` directly (the eval bypasses the
    registry-table enrichment the deployed coordinator performs).
    """
    from app.coordination_agent.s3_io import download_plan
    from app.coordination_agent.state import Execution, TaskRow

    plan_bytes = download_plan(plan_s3_uri, s3_client=s3_client)
    task_text, filtered = coord._filter_and_format_tasks(
        plan_bytes, start_input.scenario, registry
    )

    store.create_execution(
        Execution(
            execution_id=start_input.execution_id,
            app_id=registry.app_id,
            scenario=start_input.scenario,
            status="running",
            mrdr_plan_s3_uri=plan_s3_uri,
            app_registry_snapshot=registry.model_dump(),
            feature_flags=start_input.flags.model_dump(exclude_none=True),
            target_region=start_input.target_region,
        )
    )
    store.create_tasks_bulk(
        start_input.execution_id,
        [
            TaskRow(
                execution_id=start_input.execution_id,
                task_key=f"{t.stage}#{t.sno:04d}",
                stage=t.stage,
                sno=t.sno,
                work_item_raw=t.work_item_raw,
                team_responsible_raw=t.team_responsible_raw,
                scenario_flags=t.scenario_flags,
                status="not_started",
            )
            for t in filtered
        ],
    )
    return coord._build_start_prompt(start_input, registry, task_text)


def _instrument_status_tool(recorder: Recorder):
    """A drop-in ``update_task_status`` tool that records routing then persists.

    Same name/signature/description as the real local tool so the model's tool
    surface is unchanged; delegates to the real implementation for the DDB write.
    """
    from app.coordination_agent.local_tools import update_task_status as real_tool

    @tool(name="update_task_status")
    def update_task_status(
        execution_id: str, task_key: str, status: str, routed_to: str, result: str = ""
    ) -> dict:
        recorder.record_status_update(task_key=task_key, status=status, routed_to=routed_to)
        # Delegate to the real tool for the actual state transition.
        return real_tool(execution_id, task_key, status, routed_to, result)

    update_task_status.tool_spec["description"] = real_tool.tool_spec["description"]
    return update_task_status


def _instrument_approval_tool(recorder: Recorder):
    """A drop-in ``request_approval`` tool that records the request then persists.

    Recording is observability only — routing credit is never derived from an
    approval request (see ``RoutingTrace``/``ApprovalRequestRecord``). Delegates
    to the real local tool so the PENDING approval row and the ``awaiting_approval``
    execution status land in the moto-backed store, which is what the resume loop
    keys off of.
    """
    from app.coordination_agent.local_tools import request_approval as real_tool

    @tool(name="request_approval")
    def request_approval(
        execution_id: str, task_key: str, action_summary: str,
        approvers: list, approval_type: str,
    ) -> dict:
        recorder.record_approval_request(
            task_key=task_key, action_type=approval_type, action_summary=action_summary
        )
        return real_tool(execution_id, task_key, action_summary, approvers, approval_type)

    request_approval.tool_spec["description"] = real_tool.tool_spec["description"]
    return request_approval


def _build_model(bedrock_cls: Any, config: RunConfig):
    """Construct a BedrockModel honoring optional model_id / max_tokens overrides."""
    import boto3

    from app.coordination_agent.agent import MODEL_ID

    kwargs: dict[str, Any] = {
        "model_id": config.model_id or MODEL_ID,
        "boto_session": boto3.Session(region_name=_REGION),
    }
    if config.max_tokens is not None:
        kwargs["max_tokens"] = config.max_tokens
    return bedrock_cls(**kwargs)


__all__ = ["EvalEnvironment", "RunConfig", "run_case"]
