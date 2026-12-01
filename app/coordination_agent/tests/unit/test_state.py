# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Moto-backed unit tests for :mod:`app.coordination_agent.state`.

Covers every acceptance criterion in S05 task-01 and task-02 across three
pytest classes: ``TestExecutions``, ``TestTasks``, ``TestApprovals``.
"""

from __future__ import annotations

from typing import Any

import boto3
import pytest
from moto import mock_aws

from app.coordination_agent.state import (
    APPROVALS_GSI_NAME,
    Approval,
    ApprovalRequest,
    Execution,
    StateStore,
    StateTables,
    TaskRow,
    utcnow_iso,
)


# -- Fixtures ---------------------------------------------------------------------------


_REGION = "eu-central-1"
_TABLES = StateTables(
    executions="dr-executions-test",
    tasks="dr-tasks-test",
    approvals="dr-approvals-test",
)


@pytest.fixture
def store():
    """Yield a moto-backed StateStore with all three tables created."""
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name=_REGION)

        # dr_executions: PK execution_id (S).
        ddb.create_table(
            TableName=_TABLES.executions,
            KeySchema=[{"AttributeName": "execution_id", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "execution_id", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )

        # dr_tasks: PK execution_id (S), SK task_key (S).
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

        # dr_approvals: PK approval_id (S); GSI on execution_id (HASH) + status (RANGE).
        ddb.create_table(
            TableName=_TABLES.approvals,
            KeySchema=[{"AttributeName": "approval_id", "KeyType": "HASH"}],
            AttributeDefinitions=[
                {"AttributeName": "approval_id", "AttributeType": "S"},
                {"AttributeName": "execution_id", "AttributeType": "S"},
                {"AttributeName": "status", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
            GlobalSecondaryIndexes=[
                {
                    "IndexName": APPROVALS_GSI_NAME,
                    "KeySchema": [
                        {"AttributeName": "execution_id", "KeyType": "HASH"},
                        {"AttributeName": "status", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                },
            ],
        )

        yield StateStore(region=_REGION, tables=_TABLES, ddb_resource=ddb)


def _exec(
    execution_id: str = "dr-payments-annual_test-20260101T000000Z",
    **overrides: Any,
) -> Execution:
    base = {
        "execution_id": execution_id,
        "app_id": "example-app",
        "scenario": "annual_test",
        "status": "pending",
    }
    base.update(overrides)
    return Execution.model_validate(base)


def _task(
    execution_id: str = "exec-1",
    stage: str = "Pre-requisite",
    sno: int = 1,
    **overrides: Any,
) -> TaskRow:
    base = {
        "execution_id": execution_id,
        "task_key": TaskRow.build_task_key(stage, sno),
        "stage": stage,
        "sno": sno,
        "work_item_raw": f"task {stage}/{sno}",
    }
    base.update(overrides)
    return TaskRow.model_validate(base)


# -- Executions ------------------------------------------------------------------------


class TestExecutions:
    def test_create_and_get(self, store: StateStore) -> None:
        execution = _exec()
        store.create_execution(execution)

        got = store.get_execution(execution.execution_id)
        assert got is not None
        assert got.execution_id == execution.execution_id
        assert got.status == "pending"
        # started_at auto-populated by create.
        assert got.started_at is not None

    def test_get_missing_returns_none(self, store: StateStore) -> None:
        assert store.get_execution("does-not-exist") is None

    def test_create_is_idempotent_guard(self, store: StateStore) -> None:
        """AC S05/T1#1: creating twice with same id raises ConditionalCheckFailed."""
        from botocore.exceptions import ClientError  # noqa: PLC0415

        execution = _exec()
        store.create_execution(execution)

        with pytest.raises(ClientError) as exc_info:
            store.create_execution(execution)
        assert (
            exc_info.value.response["Error"]["Code"]
            == "ConditionalCheckFailedException"
        )

    def test_update_status_happy_path(self, store: StateStore) -> None:
        execution = _exec()
        store.create_execution(execution)
        store.update_execution_status(
            execution.execution_id,
            "running",
            current_stage="Pre-requisite",
            current_sno=1,
        )
        got = store.get_execution(execution.execution_id)
        assert got is not None
        assert got.status == "running"
        assert got.current_stage == "Pre-requisite"
        assert got.current_sno == 1

    def test_update_status_on_missing_row_raises(self, store: StateStore) -> None:
        from botocore.exceptions import ClientError  # noqa: PLC0415

        with pytest.raises(ClientError):
            store.update_execution_status("does-not-exist", "running")


# -- Tasks -----------------------------------------------------------------------------


class TestTasks:
    def test_create_60_tasks_bulk(self, store: StateStore) -> None:
        """AC S05/T1#2: 60 bulk-inserted rows all land."""
        tasks = [
            _task(execution_id="exec-bulk", stage="MRDR", sno=i + 1)
            for i in range(60)
        ]
        store.create_tasks_bulk("exec-bulk", tasks)

        # Spot-check first and last.
        first = store.get_task("exec-bulk", TaskRow.build_task_key("MRDR", 1))
        last = store.get_task("exec-bulk", TaskRow.build_task_key("MRDR", 60))
        assert first is not None
        assert last is not None
        assert first.sno == 1
        assert last.sno == 60

    def test_task_key_format(self) -> None:
        """Keys are sno-zero-padded so lexicographic sort = numerical sort."""
        assert TaskRow.build_task_key("MRDR", 1) == "MRDR#0001"
        assert TaskRow.build_task_key("MRDR", 60) == "MRDR#0060"
        assert TaskRow.build_task_key("MRDR", 1) < TaskRow.build_task_key("MRDR", 10)

    def test_get_pending_tasks_all(self, store: StateStore) -> None:
        tasks = [
            _task(stage="Pre-requisite", sno=1),
            _task(stage="Pre-requisite", sno=2),
            _task(stage="MRDR", sno=1),
        ]
        store.create_tasks_bulk("exec-1", tasks)

        pending = store.get_pending_tasks("exec-1")
        assert len(pending) == 3

    def test_get_pending_tasks_stage_filter(self, store: StateStore) -> None:
        """AC S05/T1#7: stage filter returns only that stage, sno-ordered."""
        tasks = [
            _task(stage="Pre-requisite", sno=2),
            _task(stage="Pre-requisite", sno=1),
            _task(stage="MRDR", sno=1),
            _task(stage="MRDR-Failback", sno=1),
        ]
        store.create_tasks_bulk("exec-1", tasks)

        pending = store.get_pending_tasks("exec-1", stage="Pre-requisite")
        assert [t.sno for t in pending] == [1, 2]  # sno-ordered
        assert all(t.stage == "Pre-requisite" for t in pending)

    def test_get_pending_excludes_non_started(self, store: StateStore) -> None:
        """Status filter excludes running/done/failed tasks."""
        tasks = [
            _task(stage="MRDR", sno=1, status="not_started"),
            _task(stage="MRDR", sno=2, status="done"),
            _task(stage="MRDR", sno=3, status="failed"),
            _task(stage="MRDR", sno=4, status="not_started"),
        ]
        store.create_tasks_bulk("exec-1", tasks)

        pending = store.get_pending_tasks("exec-1", stage="MRDR")
        assert [t.sno for t in pending] == [1, 4]

    def test_transition_happy_path(self, store: StateStore) -> None:
        """AC S05/T1#3: not_started → running is accepted and returns True."""
        task = _task(stage="MRDR", sno=1)
        store.create_tasks_bulk("exec-1", [task])

        ok = store.transition_task("exec-1", task.task_key, "not_started", "running")
        assert ok is True

        got = store.get_task("exec-1", task.task_key)
        assert got is not None
        assert got.status == "running"
        assert got.started_at is not None  # auto-populated

    def test_transition_replay_returns_false(self, store: StateStore) -> None:
        """AC S05/T1#4: second call on already-running task returns False, no change."""
        task = _task(stage="MRDR", sno=1)
        store.create_tasks_bulk("exec-1", [task])
        assert store.transition_task(
            "exec-1", task.task_key, "not_started", "running",
        ) is True

        first_started = store.get_task("exec-1", task.task_key).started_at  # type: ignore[union-attr]

        replayed = store.transition_task(
            "exec-1", task.task_key, "not_started", "running",
        )
        assert replayed is False

        # Unchanged.
        got = store.get_task("exec-1", task.task_key)
        assert got is not None
        assert got.status == "running"
        assert got.started_at == first_started

    def test_transition_to_done_sets_ended_at(self, store: StateStore) -> None:
        task = _task(stage="MRDR", sno=1, status="running")
        store.create_tasks_bulk("exec-1", [task])

        ok = store.transition_task(
            "exec-1", task.task_key, "running", "done",
            duration_seconds=12.5,
        )
        assert ok is True

        got = store.get_task("exec-1", task.task_key)
        assert got is not None
        assert got.status == "done"
        assert got.ended_at is not None
        assert got.duration_seconds == 12.5

    def test_transition_with_extra_fields(self, store: StateStore) -> None:
        task = _task(stage="MRDR", sno=1, status="running")
        store.create_tasks_bulk("exec-1", [task])

        ok = store.transition_task(
            "exec-1", task.task_key, "running", "failed",
            error={"class": "TransientToolError", "message": "ddb throttled"},
        )
        assert ok is True

        got = store.get_task("exec-1", task.task_key)
        assert got is not None
        assert got.status == "failed"
        assert got.error == {"class": "TransientToolError", "message": "ddb throttled"}

    def test_append_first_comment(self, store: StateStore) -> None:
        """AC S05/T1#5: first comment lands even when the field is absent."""
        task = _task(stage="MRDR", sno=1)
        store.create_tasks_bulk("exec-1", [task])

        store.append_task_comment(
            "exec-1", task.task_key, author="arnavk", text="kicked off",
        )

        got = store.get_task("exec-1", task.task_key)
        assert got is not None
        assert len(got.comments) == 1
        assert got.comments[0]["author"] == "arnavk"
        assert got.comments[0]["text"] == "kicked off"

    def test_append_subsequent_comments_preserve_order(self, store: StateStore) -> None:
        """AC S05/T1#6: 4th comment appended after 3 existing, preserving order."""
        initial_comments = [
            {"ts": utcnow_iso(), "author": "system", "text": f"msg {i}"}
            for i in range(1, 4)
        ]
        task = _task(stage="MRDR", sno=1, comments=initial_comments)
        store.create_tasks_bulk("exec-1", [task])

        store.append_task_comment(
            "exec-1", task.task_key, author="ops", text="msg 4",
        )

        got = store.get_task("exec-1", task.task_key)
        assert got is not None
        assert len(got.comments) == 4
        texts = [c["text"] for c in got.comments]
        assert texts == ["msg 1", "msg 2", "msg 3", "msg 4"]

    def test_get_missing_task_returns_none(self, store: StateStore) -> None:
        assert store.get_task("exec-1", "MRDR#9999") is None


# -- Approvals -------------------------------------------------------------------------


class TestApprovals:
    def test_create_returns_uuid(self, store: StateStore) -> None:
        """AC S05/T2#1: create returns a string UUID and row exists with status PENDING."""
        req = ApprovalRequest(
            execution_id="exec-1",
            action_type="destructive_action",
            action_description="stop EC2s in primary",
            resource_details='{"region":"eu-central-1"}',
        )
        approval_id = store.create_approval(req)

        # UUID format check.
        assert isinstance(approval_id, str)
        assert len(approval_id) == 36
        assert approval_id.count("-") == 4

        got = store.get_approval(approval_id)
        assert got is not None
        assert got.status == "PENDING"
        assert got.execution_id == "exec-1"
        assert got.workflow_id == "exec-1"  # dual-write during transition window
        assert got.action_type == "destructive_action"

    def test_get_missing_approval_returns_none(self, store: StateStore) -> None:
        assert store.get_approval("00000000-0000-0000-0000-000000000000") is None

    def test_list_pending_filters_by_execution_and_status(self, store: StateStore) -> None:
        """AC S05/T2#2: pending lookup ignores decided rows + other executions."""
        # 2 pending for X + 1 approved for X + 1 pending for Y.
        ids_x = [
            store.create_approval(ApprovalRequest(
                execution_id="X", action_type="tf_merge", action_description="pr1",
            )),
            store.create_approval(ApprovalRequest(
                execution_id="X", action_type="tf_merge", action_description="pr2",
            )),
            store.create_approval(ApprovalRequest(
                execution_id="X", action_type="tf_merge", action_description="pr3",
            )),
        ]
        id_y = store.create_approval(ApprovalRequest(
            execution_id="Y", action_type="tf_merge", action_description="other",
        ))

        # Decide one for X.
        assert store.record_approval_decision(
            ids_x[0], "APPROVED", decided_by="alice", reason="ok",
        ) is True

        pending = store.list_pending_approvals("X")
        pending_ids = {a.approval_id for a in pending}
        assert pending_ids == {ids_x[1], ids_x[2]}
        assert id_y not in pending_ids

    def test_record_decision_happy_path(self, store: StateStore) -> None:
        """AC S05/T2#3: decision recorded, row shows approved + metadata."""
        approval_id = store.create_approval(ApprovalRequest(
            execution_id="exec-1",
            action_type="go_no_go",
            action_description="proceed with cleanup",
        ))

        ok = store.record_approval_decision(
            approval_id, "APPROVED", decided_by="alice", reason="tests green",
        )
        assert ok is True

        got = store.get_approval(approval_id)
        assert got is not None
        assert got.status == "APPROVED"
        assert got.decided_by == "alice"
        assert got.decision_reason == "tests green"
        assert got.decided_at is not None

    def test_decision_on_already_decided_returns_false(self, store: StateStore) -> None:
        """AC S05/T2#4: second decision on already-decided approval rejected."""
        approval_id = store.create_approval(ApprovalRequest(
            execution_id="exec-1",
            action_type="go_no_go",
            action_description="p",
        ))
        assert store.record_approval_decision(
            approval_id, "APPROVED", decided_by="alice", reason="ok",
        ) is True

        second = store.record_approval_decision(
            approval_id, "REJECTED", decided_by="bob", reason="too late",
        )
        assert second is False

        # Unchanged.
        got = store.get_approval(approval_id)
        assert got is not None
        assert got.status == "APPROVED"
        assert got.decided_by == "alice"

    def test_decision_on_missing_approval_returns_false(self, store: StateStore) -> None:
        """AC S05/T2#5: decision on non-existent id returns False (not raise)."""
        ok = store.record_approval_decision(
            "00000000-0000-0000-0000-000000000000",
            "APPROVED", decided_by="alice", reason="ok",
        )
        assert ok is False

    def test_approval_model_accepts_all_documented_fields(self) -> None:
        """Sanity: the pydantic model shape matches the §5.1.3 schema."""
        data = {
            "approval_id": "a",
            "execution_id": "e",
            "workflow_id": "e",
            "task_key": "MRDR#0001",
            "action_type": "destructive_action",
            "action_description": "stop",
            "resource_details": "{}",
            "approvers": ["alice@example.com"],
            "status": "PENDING",
            "requested_at": utcnow_iso(),
            "requested_by": "infra_agent",
        }
        approval = Approval.model_validate(data)
        assert approval.approvers == ["alice@example.com"]
        assert approval.requested_by == "infra_agent"
