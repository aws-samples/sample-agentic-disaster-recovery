# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for the coordinator's entrypoint payload models.

Covers S01 task-01 acceptance criteria 6 and 7 plus broader coverage of the
``CoordinatorPayload`` discriminated union and the nested registry + approval
models.
"""

from __future__ import annotations

import pytest
from pydantic import TypeAdapter, ValidationError

from app.coordination_agent.payload import (
    AppRegistry,
    ApprovalDecision,
    ContinueDrInput,
    CoordinatorPayload,
    StartDrInput,
)


# -- Fixtures -----------------------------------------------------------------------------


def _valid_registry() -> dict:
    return {
        "app_id": "example-app",
        "business_unit": "example-bu",
        "sub_app": None,
        "primary_region": "eu-central-1",
        "dr_region": "eu-west-1",
        "rpo_hours": 24,
        "approval_contacts": ["owner@example.com"],
        "git": {
            "git_provider": "github",
            "primary_repo": "example-app",
            "dr_repo": "example-app-dr",
            "git_org": "agentic-dr",
        },
        "iac": {
            "iac_provider": "terraform_cloud",
            "tf_organization": "agentic-dr",
            "primary_location": "example-app-prod",
            "secondary_location": "example-app-dr",
        },
    }


def _start_dr_payload() -> dict:
    return {
        "command": "start_dr",
        "execution_id": "exec-001",
        "app_id": "example-app",
        "scenario": "annual_test",
        "target_region": "eu-west-1",
    }


def _continue_dr_payload() -> dict:
    return {
        "command": "continue_dr",
        "execution_id": "exec-001",
    }


# -- Discriminator routing (AC 6) ---------------------------------------------------------


def test_payload_discriminator_routes_start_dr() -> None:
    adapter = TypeAdapter(CoordinatorPayload)
    result = adapter.validate_python(_start_dr_payload())
    assert isinstance(result, StartDrInput)
    assert result.command == "start_dr"
    assert result.app_id == "example-app"
    assert result.target_region == "eu-west-1"
    assert result.scenario == "annual_test"


def test_payload_discriminator_routes_continue_dr() -> None:
    adapter = TypeAdapter(CoordinatorPayload)
    result = adapter.validate_python(_continue_dr_payload())
    assert isinstance(result, ContinueDrInput)
    assert result.command == "continue_dr"
    assert result.approval_decision is None


# -- Unknown command rejection (AC 7) -----------------------------------------------------


def test_payload_rejects_unknown_command() -> None:
    adapter = TypeAdapter(CoordinatorPayload)
    with pytest.raises(ValidationError) as exc_info:
        adapter.validate_python({"command": "teleport", "execution_id": "x"})
    assert "teleport" in str(exc_info.value) or "command" in str(exc_info.value)


def test_payload_rejects_missing_command() -> None:
    adapter = TypeAdapter(CoordinatorPayload)
    with pytest.raises(ValidationError):
        adapter.validate_python({"execution_id": "x"})


# -- start_dr validation ------------------------------------------------------------------


def test_start_dr_rejects_missing_execution_id() -> None:
    payload = _start_dr_payload()
    del payload["execution_id"]
    with pytest.raises(ValidationError):
        StartDrInput.model_validate(payload)


def test_start_dr_rejects_empty_execution_id() -> None:
    payload = _start_dr_payload()
    payload["execution_id"] = ""
    with pytest.raises(ValidationError):
        StartDrInput.model_validate(payload)


def test_start_dr_rejects_missing_target_region() -> None:
    payload = _start_dr_payload()
    del payload["target_region"]
    with pytest.raises(ValidationError):
        StartDrInput.model_validate(payload)


def test_start_dr_rejects_empty_app_id() -> None:
    payload = _start_dr_payload()
    payload["app_id"] = ""
    with pytest.raises(ValidationError):
        StartDrInput.model_validate(payload)


def test_start_dr_rejects_inline_app_registry() -> None:
    # Hard cut: the registry is enriched coordinator-side, never passed inline.
    payload = _start_dr_payload()
    payload["app_registry"] = _valid_registry()
    with pytest.raises(ValidationError):
        StartDrInput.model_validate(payload)


def test_start_dr_rejects_unknown_scenario() -> None:
    payload = _start_dr_payload()
    payload["scenario"] = "unplanned_chaos"
    with pytest.raises(ValidationError):
        StartDrInput.model_validate(payload)


def test_start_dr_flags_default_empty() -> None:
    payload = _start_dr_payload()
    # no flags key
    parsed = StartDrInput.model_validate(payload)
    assert parsed.flags.dry_run is None
    assert parsed.flags.infra_writes_enabled is None


def test_start_dr_accepts_flag_overrides() -> None:
    payload = _start_dr_payload()
    payload["flags"] = {"dry_run": True, "infra_writes_enabled": False}
    parsed = StartDrInput.model_validate(payload)
    assert parsed.flags.dry_run is True
    assert parsed.flags.infra_writes_enabled is False


# -- continue_dr validation ---------------------------------------------------------------


def test_continue_dr_with_approval_decision() -> None:
    payload = {
        "command": "continue_dr",
        "execution_id": "exec-001",
        "approval_decision": {
            "approval_id": "apr-xyz",
            "decision": "approved",
            "decided_by": "alice",
            "reason": "plan looks safe",
        },
    }
    parsed = ContinueDrInput.model_validate(payload)
    assert parsed.approval_decision is not None
    assert parsed.approval_decision.decision == "approved"


def test_continue_dr_rejects_bad_decision_value() -> None:
    payload = {
        "command": "continue_dr",
        "execution_id": "x",
        "approval_decision": {
            "approval_id": "a",
            "decision": "maybe",
            "decided_by": "alice",
        },
    }
    with pytest.raises(ValidationError):
        ContinueDrInput.model_validate(payload)


# -- AppRegistry validation ---------------------------------------------------------------


def test_app_registry_rejects_negative_rpo() -> None:
    payload = _valid_registry()
    payload["rpo_hours"] = -1
    with pytest.raises(ValidationError):
        AppRegistry.model_validate(payload)


def test_app_registry_accepts_zero_rpo() -> None:
    payload = _valid_registry()
    payload["rpo_hours"] = 0
    registry = AppRegistry.model_validate(payload)
    assert registry.rpo_hours == 0


def test_app_registry_parses_nested_git_and_iac() -> None:
    registry = AppRegistry.model_validate(_valid_registry())
    assert registry.git.git_provider == "github"
    assert registry.git.primary_repo == "example-app"
    assert registry.iac.iac_provider == "terraform_cloud"
    assert registry.iac.primary_location == "example-app-prod"


def test_app_registry_requires_git_and_iac() -> None:
    payload = _valid_registry()
    del payload["git"]
    with pytest.raises(ValidationError):
        AppRegistry.model_validate(payload)


def test_app_registry_rejects_unknown_iac_provider() -> None:
    payload = _valid_registry()
    payload["iac"]["iac_provider"] = "pulumi"
    with pytest.raises(ValidationError):
        AppRegistry.model_validate(payload)


# -- ApprovalDecision ---------------------------------------------------------------------


def test_approval_decision_reason_optional() -> None:
    decision = ApprovalDecision(
        approval_id="a",
        decision="rejected",
        decided_by="bob",
    )
    assert decision.reason is None
