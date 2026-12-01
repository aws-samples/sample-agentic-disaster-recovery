# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Local dev harness — run the coordinator end-to-end against moto-backed AWS
without deploying to AgentCore Runtime.

Usage::

    python -m app.coordination_agent.run_local --payload path/to/payload.json

Steps:
  1. Spin up moto mocks for S3 and DDB.
  2. Create the three state tables + the plans bucket.
  3. Upload the plan xlsx bytes to the convention key
     ``{app_id}/mrdr-plan.xlsx`` (reads from disk under the ``--plan-file`` flag),
     matching how the coordinator derives the plan URI.
  4. Call :func:`coordinator_entrypoint` and print each event with ANSI colour.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any


_ANSI_COLOURS: dict[str, str] = {
    "chunk_started": "\033[1;36m",       # bold cyan
    "task_started": "\033[0;36m",        # cyan
    "task_completed": "\033[0;32m",      # green
    "task_failed": "\033[0;31m",         # red
    "task_skipped": "\033[0;33m",        # yellow
    "stage_completed": "\033[1;35m",     # bold magenta
    "approval_needed": "\033[0;33m",     # yellow
    "approval_recorded": "\033[0;32m",   # green
    "chunk_completed": "\033[1;32m",     # bold green
}
_RESET = "\033[0m"


def _colour(event_type: str, text: str) -> str:
    if not sys.stdout.isatty():
        return text
    return f"{_ANSI_COLOURS.get(event_type, '')}{text}{_RESET}"


def _setup_moto() -> tuple[Any, Any, Any]:
    """Initialise moto + the three DDB tables + the plans bucket.

    Returns ``(ddb_resource, s3_client, mock_context)``. The caller must keep
    the mock context alive for the duration of the run.
    """
    import boto3  # noqa: PLC0415
    from moto import mock_aws  # noqa: PLC0415

    from app.coordination_agent.state import APPROVALS_GSI_NAME  # noqa: PLC0415

    region = "eu-central-1"
    ctx = mock_aws()
    ctx.__enter__()

    ddb = boto3.resource("dynamodb", region_name=region)
    ddb.create_table(
        TableName="dr-executions-local",
        KeySchema=[{"AttributeName": "execution_id", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "execution_id", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )
    ddb.create_table(
        TableName="dr-tasks-local",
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
    ddb.create_table(
        TableName="dr-approvals-local",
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

    s3 = boto3.client("s3", region_name=region)
    s3.create_bucket(
        Bucket="dr-plans-local",
        CreateBucketConfiguration={"LocationConstraint": region},
    )
    return ddb, s3, ctx


async def _run(payload: dict[str, Any], plan_path: Path | None) -> int:
    from app.coordination_agent.coordinator import (  # noqa: PLC0415
        coordinator_entrypoint,
    )
    from app.coordination_agent.state import (  # noqa: PLC0415
        StateStore,
        StateTables,
    )

    ddb, s3, _mock_ctx = _setup_moto()

    # Seed the plan bytes if a file was provided. The coordinator now computes
    # the plan URI by convention ({PLANS_BUCKET}/{app_id}/mrdr-plan.xlsx), so seed
    # it at that key using the payload's app_id.
    # NOTE: this harness also predates the current entrypoint wiring (see the
    # coordinator import below) and needs a separate refresh to run end-to-end,
    # including seeding a dr-application-registry row for enrichment.
    if plan_path is not None and plan_path.exists():
        app_id = payload.get("app_id", "local-app")
        key_path = f"{app_id}/mrdr-plan.xlsx"
        s3.put_object(Bucket="dr-plans-local", Key=key_path, Body=plan_path.read_bytes())

    store = StateStore(
        region="eu-central-1",
        tables=StateTables(
            executions="dr-executions-local",
            tasks="dr-tasks-local",
            approvals="dr-approvals-local",
        ),
        ddb_resource=ddb,
    )

    async for line in coordinator_entrypoint(
        payload,
        state_store=store,
        s3_client=s3,
        env={
            "DDB_EXECUTIONS_TABLE": "dr-executions-local",
            "DDB_TASKS_TABLE": "dr-tasks-local",
            "DDB_APPROVALS_TABLE": "dr-approvals-local",
        },
    ):
        event = json.loads(line)
        print(_colour(event["type"], line.rstrip()))

    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Local coordinator harness")
    parser.add_argument(
        "--payload", required=True, type=Path,
        help="Path to a JSON payload file (start_dr or continue_dr).",
    )
    parser.add_argument(
        "--plan-file", type=Path, default=None,
        help="Optional path to an MRDR xlsx plan to seed into moto S3.",
    )
    args = parser.parse_args()

    payload = json.loads(args.payload.read_text())
    exit_code = asyncio.run(_run(payload, args.plan_file))
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
