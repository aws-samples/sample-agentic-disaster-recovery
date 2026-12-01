# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for local_tools.py and agent.py prompt builders."""

from __future__ import annotations

import sys
import types
from typing import Any
from unittest.mock import MagicMock

# Stub out bedrock_agentcore before importing agent.py
_agentcore_stub = types.ModuleType("bedrock_agentcore")
_runtime_stub = types.ModuleType("bedrock_agentcore.runtime")
_runtime_stub.BedrockAgentCoreApp = MagicMock()  # type: ignore[attr-defined]
_agentcore_stub.runtime = _runtime_stub  # type: ignore[attr-defined]
sys.modules.setdefault("bedrock_agentcore", _agentcore_stub)
sys.modules.setdefault("bedrock_agentcore.runtime", _runtime_stub)

# Also stub streamablehttp_client_with_sigv4 utility if not available
_utils_mod_name = "app.coordination_agent.utils"
if _utils_mod_name not in sys.modules:
    _utils_stub = types.ModuleType(_utils_mod_name)
    _utils_stub.streamablehttp_client_with_sigv4 = MagicMock()  # type: ignore[attr-defined]
    sys.modules[_utils_mod_name] = _utils_stub

import boto3
import pytest
from moto import mock_aws

from app.coordination_agent.state import (
    APPROVALS_GSI_NAME,
    ApprovalRequest,
    Execution,
    StateStore,
    StateTables,
    TaskRow,
)

_REGION = "eu-central-1"
_TABLES = StateTables(
    executions="test-executions",
    tasks="test-tasks",
    approvals="test-approvals",
)


@pytest.fixture
def store():
    """Yield a moto-backed StateStore with all three tables created."""
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name=_REGION)
        ddb.create_table(
            TableName=_TABLES.executions,
            KeySchema=[{"AttributeName": "execution_id", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "execution_id", "AttributeType": "S"}],
            BillingMode="PAY_PER_REQUEST",
        )
        ddb.create_table(
            TableName=_TABLES.tasks,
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
            TableName=_TABLES.approvals,
            KeySchema=[{"AttributeName": "approval_id", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "approval_id", "AttributeType": "S"},
                {"AttributeName": "execution_id", "AttributeType": "S"},
                {"AttributeName": "status", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[{
                "IndexName": APPROVALS_GSI_NAME,
                "KeySchema": [
                    {"AttributeName": "execution_id", "KeyType": "HASH"},
                    {"AttributeName": "status", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            }],
            BillingMode="PAY_PER_REQUEST",
        )
        yield StateStore(region=_REGION, tables=_TABLES, ddb_resource=ddb)


def _make_execution(execution_id: str = "exec-001", **overrides: Any) -> Execution:
    base = {"execution_id": execution_id, "app_id": "payments", "scenario": "annual_test", "status": "running"}
    base.update(overrides)
    return Execution.model_validate(base)


def _make_task(execution_id: str = "exec-001", task_key: str = "MRDR#0001", **overrides: Any) -> TaskRow:
    base = {
        "execution_id": execution_id,
        "task_key": task_key,
        "stage": "MRDR",
        "sno": 1,
        "work_item_raw": "Stop EC2 instances",
        "status": "not_started",
    }
    base.update(overrides)
    return TaskRow.model_validate(base)


# ======================================================================================
# 1. local_tools tests
# ======================================================================================


class TestLocalTools:
    """Tests for the @tool functions in local_tools.py."""

    @pytest.mark.skip(reason="No fixture xlsx at tests/unit/fixtures/sample_plan.xlsx")
    def test_parse_mrdr_plan(self, store):
        pass

    def test_request_approval(self, store):
        from app.coordination_agent.local_tools import request_approval, set_state_store

        set_state_store(store)
        store.create_execution(_make_execution())

        result = request_approval(
            execution_id="exec-001",
            task_key="MRDR#0001",
            action_summary="Stop production EC2",
            approvers=["admin@example.com"],
            approval_type="destructive_action",
        )

        assert result["status"] == "pending"
        assert "approval_id" in result

        # Verify DDB state
        approval = store.get_approval(result["approval_id"])
        assert approval is not None
        assert approval.execution_id == "exec-001"
        assert approval.action_type == "destructive_action"

        execution = store.get_execution("exec-001")
        assert execution.status == "awaiting_approval"

    def test_update_task_status(self, store):
        from app.coordination_agent.local_tools import set_state_store, update_task_status

        set_state_store(store)
        store.create_execution(_make_execution())
        store.create_tasks_bulk("exec-001", [_make_task()])

        result = update_task_status(
            execution_id="exec-001",
            task_key="MRDR#0001",
            status="running",
            result="Started processing",
        )

        assert result["transitioned"] is True
        assert result["status"] == "running"

        task = store.get_task("exec-001", "MRDR#0001")
        assert task.status == "running"

    def test_update_execution_status(self, store):
        from app.coordination_agent.local_tools import set_state_store, update_execution_status

        set_state_store(store)
        store.create_execution(_make_execution())

        result = update_execution_status(execution_id="exec-001", status="done")

        assert result["status"] == "done"
        execution = store.get_execution("exec-001")
        assert execution.status == "done"

    def test_get_execution_state(self, store):
        from app.coordination_agent.local_tools import get_execution_state, set_state_store

        set_state_store(store)
        store.create_execution(_make_execution())
        store.create_tasks_bulk("exec-001", [
            _make_task(task_key="MRDR#0001"),
            _make_task(task_key="MRDR#0002", sno=2, work_item_raw="Validate failover"),
        ])

        result = get_execution_state(execution_id="exec-001")

        assert result["execution_id"] == "exec-001"
        assert result["status"] == "running"
        assert result["pending_task_count"] == 2
        assert len(result["pending_tasks"]) == 2
        assert all("task_key" in t and "work_item" in t for t in result["pending_tasks"])


# ======================================================================================
# 2. Prompt builder tests
# ======================================================================================


class TestPromptBuilders:
    """Tests for _build_start_prompt and _build_resume_prompt."""

    def test_build_start_prompt(self):
        from app.coordination_agent.agent import _build_start_prompt
        from app.coordination_agent.payload import (
            AppRegistry,
            CoordinatorFlagsInput,
            GitConfig,
            IaCConfig,
            StartDrInput,
        )

        payload = StartDrInput(
            command="start_dr",
            execution_id="exec-abc",
            app_id="payments",
            scenario="annual_test",
            target_region="eu-west-1",
            flags=CoordinatorFlagsInput(dry_run=True),
        )
        app_registry = AppRegistry(
            app_id="payments",
            business_unit="finance",
            primary_region="eu-central-1",
            dr_region="eu-west-1",
            rpo_hours=24,
            git=GitConfig(git_provider="github", primary_repo="payments", git_org="agentic-dr"),
            iac=IaCConfig(
                iac_provider="terraform_cloud",
                tf_organization="agentic-dr",
                primary_location="payments-ws",
            ),
        )
        task_list = "[MRDR#0001] (MRDR #1) Stop EC2"

        result = _build_start_prompt(payload, app_registry, task_list)

        assert "exec-abc" in result
        assert "annual_test" in result
        assert "payments" in result
        assert "eu-west-1" in result  # target_region
        assert "True" in result  # dry_run
        assert "Stop EC2" in result

    def test_build_resume_prompt(self):
        from app.coordination_agent.agent import _build_resume_prompt

        pending = [
            _make_task(task_key="MRDR#0002", work_item_raw="Validate DNS"),
            _make_task(task_key="MRDR#0003", sno=3, work_item_raw="Run smoke tests"),
        ]
        decision = {"decision": "approved", "decided_by": "admin@example.com", "reason": "Looks good"}

        result = _build_resume_prompt("exec-001", pending, decision)

        assert "exec-001" in result
        assert "2 tasks remaining" in result
        assert "Validate DNS" in result
        assert "Run smoke tests" in result
        assert "approved" in result
        assert "admin@example.com" in result


# ======================================================================================
# 3. Filter and format tasks test
# ======================================================================================


class TestFilterAndFormatTasks:
    """Tests for _filter_and_format_tasks from agent.py."""

    def _make_plan_bytes(self) -> bytes:
        """Create a minimal xlsx with known tasks for testing."""
        import openpyxl

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "MRDRPRODPlan"

        # Header row — must match parser expectations exactly
        headers = [
            "Stage", "Sno", "Work item", "Team Responsible",
            "Migration", "Initial MRDR Test", "Annual DR Test", "DR Event",
        ]
        ws.append(headers)

        # Task rows
        ws.append(["Pre-requisite", 1, "Check <app name> readiness for <business unit>", "CCOE", "Y", "Y", "Y", "Y"])
        ws.append(["MRDR", 2, "Stop <app name> instances", "CCOE", "N", "N", "Y", "Y"])
        ws.append(["MRDR", 3, "Merge <sub-app> terraform PR", "CCOE", "Y", "N", "N", "N"])

        import io
        buf = io.BytesIO()
        wb.save(buf)
        return buf.getvalue()

    def test_filters_by_scenario(self):
        from app.coordination_agent.agent import _filter_and_format_tasks
        from app.coordination_agent.payload import AppRegistry, GitConfig, IaCConfig

        registry = AppRegistry(
            app_id="payments",
            business_unit="finance",
            primary_region="eu-central-1",
            dr_region="eu-west-1",
            rpo_hours=24,
            git=GitConfig(git_provider="github", primary_repo="payments", git_org="org"),
            iac=IaCConfig(iac_provider="terraform", primary_location="payments-state"),
        )

        text, tasks = _filter_and_format_tasks(self._make_plan_bytes(), "annual_test", registry)

        # annual_test should match rows 1 and 2 (Y in "Annual DR Test")
        assert len(tasks) == 2
        assert "Pre-requisite#0001" in text
        assert "MRDR#0002" in text
        # Row 3 (migration only) should NOT appear
        assert "MRDR#0003" not in text

    def test_placeholder_resolution(self):
        from app.coordination_agent.agent import _filter_and_format_tasks
        from app.coordination_agent.payload import AppRegistry, GitConfig, IaCConfig

        registry = AppRegistry(
            app_id="payments",
            business_unit="finance",
            sub_app="payments-api",
            primary_region="eu-central-1",
            dr_region="eu-west-1",
            rpo_hours=24,
            git=GitConfig(git_provider="github", primary_repo="payments", git_org="org"),
            iac=IaCConfig(iac_provider="terraform", primary_location="payments-state"),
        )

        text, _ = _filter_and_format_tasks(self._make_plan_bytes(), "migration", registry)

        assert "payments" in text
        assert "finance" in text
        assert "payments-api" in text
        assert "<app name>" not in text
        assert "<business unit>" not in text
        assert "<sub-app>" not in text
