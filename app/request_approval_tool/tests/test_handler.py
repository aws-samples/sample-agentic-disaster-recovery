# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for the request_approval Path A Lambda (S15/T2).

Covers:
* PUT of unified-schema fields (requested_by, optional execution_id /
  task_key) alongside the v1 schema.
* Decision polling with short POLL_INTERVAL + TIMEOUT for fast tests.
* Approved / rejected / timeout branches.
* Missing action_description → error response.
* Output shape stability (status / content[*].type / text) — downstream
  parsers depend on this.
"""

from __future__ import annotations

import json
import os
import time
from typing import Any, Iterator
from unittest import mock

import boto3
import pytest
from moto import mock_aws

import handler


_REGION = "eu-central-1"
_TABLE_NAME = "dr-approvals-req-test"


@pytest.fixture(autouse=True)
def _fast_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    """Shrink the poll loop so tests run in milliseconds, not minutes."""
    monkeypatch.setattr(handler, "POLL_INTERVAL", 0)
    monkeypatch.setattr(handler, "TIMEOUT", 1)


@pytest.fixture(autouse=True)
def _reset_table_singleton() -> None:
    """Reset the module-level client cache so each test hits a fresh moto."""
    handler._dynamodb = None
    handler._table = None


@pytest.fixture
def approval_table() -> Iterator[Any]:
    """Create the DDB table inside a moto context.

    Patches TABLE_NAME so the handler reads + writes the moto-managed
    table, not the default agentic-dr-approvals.
    """
    with mock_aws():
        old = handler.TABLE_NAME
        handler.TABLE_NAME = _TABLE_NAME
        try:
            ddb = boto3.resource("dynamodb", region_name=_REGION)
            ddb.create_table(
                TableName=_TABLE_NAME,
                KeySchema=[{"AttributeName": "approval_id", "KeyType": "HASH"}],
                AttributeDefinitions=[
                    {"AttributeName": "approval_id", "AttributeType": "S"},
                ],
                BillingMode="PAY_PER_REQUEST",
            )
            table = ddb.Table(_TABLE_NAME)
            yield table
        finally:
            handler.TABLE_NAME = old
            handler._dynamodb = None
            handler._table = None


def _base_event(**overrides: Any) -> dict:
    event = {
        "action_description": "Stop primary EC2 instances",
        "action_type": "stop_instances",
        "resource_details": {"instance_ids": ["i-1", "i-2"]},
        "workflow_id": "exec-test-1",
    }
    event.update(overrides)
    return event


# -- Schema + put_item ----------------------------------------------------------------


class TestPutItem:
    def test_pending_row_written_with_v1_fields(self, approval_table) -> None:
        """Decide immediately so the loop exits without polling — we only
        care about the initial put_item here."""
        approval_id_captured: list[str] = []

        original_put = approval_table.put_item

        def _spy_put(Item):
            approval_id_captured.append(Item["approval_id"])
            # Pre-decide the row so the handler returns on first poll.
            Item["status"] = "APPROVED"
            return original_put(Item=Item)

        with mock.patch.object(approval_table, "put_item", side_effect=_spy_put):
            # Can't patch the raw put_item because the handler goes through
            # its own _table_handle(); instead seed after the fact.
            pass

        # Use the "pre-decided row" trick: seed a row that already says
        # APPROVED with the approval_id the handler will generate. Since
        # handler generates uuid4, we need a different approach: let the
        # handler put the PENDING row, then grab the approval_id out of
        # the timeout error message OR by scanning.
        #
        # Simpler: decide the row BETWEEN put and poll. We can't easily do
        # that without threading; instead, rely on POLL_INTERVAL=0 +
        # TIMEOUT=1 so the test finishes quickly even if we let it hit
        # the timeout branch. We then assert on the PENDING row that
        # got written and never decided.
        result = handler.lambda_handler(_base_event(), None)
        # Timeout branch expected.
        assert result["status"] == "error"
        text = result["content"][0]["text"]
        assert "Approval timed out" in text
        # Extract the approval_id from the timeout message so we can scan.
        approval_id = text.rsplit("Approval ID:", 1)[-1].strip()

        stored = approval_table.get_item(Key={"approval_id": approval_id})["Item"]
        assert stored["workflow_id"] == "exec-test-1"
        assert stored["action_type"] == "stop_instances"
        assert stored["action_description"] == "Stop primary EC2 instances"
        assert stored["status"] == "PENDING"
        assert stored["requested_by"] == "infra_agent"  # default
        assert json.loads(stored["resource_details"])["instance_ids"] == ["i-1", "i-2"]
        # v2 optional fields not present when not supplied.
        assert "execution_id" not in stored
        assert "task_key" not in stored

    def test_v2_optional_fields_populated_when_supplied(self, approval_table) -> None:
        handler.lambda_handler(
            _base_event(
                execution_id="exec-abc",
                task_key="MRDR#01",
                requested_by="code_agent",
            ),
            None,
        )
        # Scan for the row (we don't know the generated approval_id).
        scan = approval_table.scan()
        items = scan["Items"]
        assert len(items) == 1
        stored = items[0]
        assert stored["execution_id"] == "exec-abc"
        assert stored["task_key"] == "MRDR#01"
        assert stored["requested_by"] == "code_agent"

    def test_execution_id_falls_through_to_workflow_id_when_absent(
        self, approval_table,
    ) -> None:
        """When only execution_id is supplied (no workflow_id), workflow_id
        defaults to execution_id so v1 consumers see a populated row."""
        handler.lambda_handler(
            {
                "action_description": "policy gate",
                "execution_id": "exec-only",
            },
            None,
        )
        stored = approval_table.scan()["Items"][0]
        assert stored["execution_id"] == "exec-only"
        assert stored["workflow_id"] == "exec-only"

    def test_missing_action_description_returns_error(self, approval_table) -> None:
        result = handler.lambda_handler({"action_type": "x"}, None)
        assert result["status"] == "error"
        assert "action_description" in result["content"][0]["text"]


# -- Decision polling -----------------------------------------------------------------


class TestDecisions:
    def _pre_decided_row(
        self, approval_table, decision: str, reason: str | None = None,
    ) -> str:
        """Write a pre-decided row and return its approval_id.

        The handler will generate a DIFFERENT approval_id on its next
        put_item — we patch uuid.uuid4 so both ids match, guaranteeing
        the polling loop finds the pre-decided state.
        """
        forced_id = "12345678-1234-1234-1234-123456789abc"
        approval_table.put_item(Item={
            "approval_id": forced_id,
            "workflow_id": "exec-test-1",
            "action_type": "stop_instances",
            "action_description": "stop ec2",
            "resource_details": "{}",
            "status": decision,
            "requested_at": "2024-01-01T00:00:00Z",
            "requested_by": "infra_agent",
            "decided_at": "2024-01-01T00:00:05Z",
            "decision_reason": reason,
        })
        return forced_id

    def test_approved_returns_approved_text(
        self, approval_table, monkeypatch,
    ) -> None:
        forced_id = self._pre_decided_row(approval_table, "APPROVED")
        fake_uuid = mock.MagicMock()
        fake_uuid.__str__ = lambda _: forced_id
        monkeypatch.setattr(handler.uuid, "uuid4", lambda: fake_uuid)

        result = handler.lambda_handler(_base_event(), None)
        assert result == {
            "status": "success",
            "content": [{"type": "text", "text": "APPROVED"}],
        }

    def test_rejected_returns_reason(self, approval_table, monkeypatch) -> None:
        forced_id = self._pre_decided_row(
            approval_table, "REJECTED", reason="unsafe action",
        )
        fake_uuid = mock.MagicMock()
        fake_uuid.__str__ = lambda _: forced_id
        monkeypatch.setattr(handler.uuid, "uuid4", lambda: fake_uuid)

        result = handler.lambda_handler(_base_event(), None)
        assert result["status"] == "success"
        assert result["content"][0]["text"] == "REJECTED: unsafe action"

    def test_rejected_without_reason(self, approval_table, monkeypatch) -> None:
        forced_id = self._pre_decided_row(approval_table, "REJECTED", reason=None)
        fake_uuid = mock.MagicMock()
        fake_uuid.__str__ = lambda _: forced_id
        monkeypatch.setattr(handler.uuid, "uuid4", lambda: fake_uuid)

        result = handler.lambda_handler(_base_event(), None)
        assert "REJECTED: No reason provided" in result["content"][0]["text"]

    def test_timeout_includes_approval_id(self, approval_table) -> None:
        """Timeout message must include the approval_id so the caller can
        escalate to Path B (design §6.3.3)."""
        result = handler.lambda_handler(_base_event(), None)
        assert result["status"] == "error"
        text = result["content"][0]["text"]
        assert "Approval timed out after 1 seconds" in text
        assert "Approval ID:" in text


# -- put_item failure ------------------------------------------------------------------


class TestPutItemFailure:
    def test_dynamodb_failure_returns_error(self, approval_table, monkeypatch) -> None:
        """When DDB put_item raises, the Lambda returns a structured error
        rather than propagating the exception."""
        def _boom(**_):
            raise RuntimeError("throttled")
        monkeypatch.setattr(
            handler._table_handle(), "put_item", _boom,
        )
        result = handler.lambda_handler(_base_event(), None)
        assert result["status"] == "error"
        assert "Failed to create approval request" in result["content"][0]["text"]
        assert "RuntimeError" in result["content"][0]["text"]


# -- Output shape stability ------------------------------------------------------------


class TestOutputShape:
    def test_success_shape(self, approval_table, monkeypatch) -> None:
        forced_id = "11111111-2222-3333-4444-555555555555"
        approval_table.put_item(Item={
            "approval_id": forced_id,
            "workflow_id": "x",
            "action_type": "x",
            "action_description": "x",
            "resource_details": "{}",
            "status": "APPROVED",
            "requested_at": "2024-01-01T00:00:00Z",
        })
        fake_uuid = mock.MagicMock()
        fake_uuid.__str__ = lambda _: forced_id
        monkeypatch.setattr(handler.uuid, "uuid4", lambda: fake_uuid)

        result = handler.lambda_handler(_base_event(), None)
        assert set(result.keys()) == {"status", "content"}
        assert isinstance(result["content"], list)
        assert all(set(c.keys()) == {"type", "text"} for c in result["content"])
