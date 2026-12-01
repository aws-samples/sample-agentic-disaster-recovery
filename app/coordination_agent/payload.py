# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Coordinator entrypoint payload — what the runtime receives on invocation.

The coordinator's ``@app.entrypoint`` accepts a JSON payload with a ``command``
discriminator that routes to one of two handlers:

- ``start_dr``: kicks off a fresh DR execution for a registered application.
  The caller passes only ``app_id`` + ``scenario`` + ``target_region``; the
  coordinator enriches the full registry entry from DynamoDB.
- ``continue_dr``: resumes a paused execution after an approval decision lands.

See design §4.2 for the full payload contract.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


Scenario = Literal["migration", "initial_test", "annual_test", "dr_event"]
"""The four scenario kinds supported by the MRDR plan (design §2 R03)."""


GitProvider = Literal["github", "gitlab", "ado"]
"""Supported git hosting providers."""

IaCProvider = Literal["cf", "terraform", "cdk", "terraform_cloud"]
"""Supported Infrastructure-as-Code providers."""


class GitConfig(BaseModel):
    """Git repository configuration for the application.

    Mirrors the control-panel onboarding ``GitConfig`` so the registry row and
    the coordinator agree on one shape (nested ``git`` object).
    """

    model_config = ConfigDict(extra="forbid")

    git_provider: GitProvider = Field(..., description="Git hosting provider.")
    primary_repo: str = Field(
        ..., min_length=1, description="Repository for the primary infrastructure code."
    )
    dr_repo: str | None = Field(
        default=None,
        description="Repository for the DR infrastructure code (where the code agent commits).",
    )
    git_org: str | None = Field(
        default=None,
        description="GitHub org/owner or Azure DevOps organisation. Required for github/ado.",
    )
    gitlab_base_url: str | None = Field(
        default=None,
        description="Base URL of the GitLab instance. Required for gitlab.",
    )
    ado_project: str | None = Field(
        default=None, description="Azure DevOps project. Required for ado."
    )


class IaCConfig(BaseModel):
    """Infrastructure-as-Code configuration for the application.

    ``primary_location``/``secondary_location`` meaning depends on ``iac_provider``:
    an S3 state bucket (terraform), a TFC workspace (terraform_cloud), or a
    CloudFormation/CDK stack ARN (cf/cdk).
    """

    model_config = ConfigDict(extra="forbid")

    iac_provider: IaCProvider = Field(..., description="Infrastructure-as-Code provider.")
    tf_organization: str | None = Field(
        default=None,
        description="Terraform Cloud organisation. Required for terraform_cloud.",
    )
    primary_location: str = Field(
        ..., min_length=1, description="Primary state/stack location (meaning per provider)."
    )
    secondary_location: str | None = Field(
        default=None, description="DR state/stack location (meaning per provider)."
    )


class AppRegistry(BaseModel):
    """Registry entry for the application being failed over.

    Enriched by the coordinator from the ``dr-application-registry`` DynamoDB
    table at ``start_dr`` time — callers pass only ``app_id`` on the invocation.
    Shape is kept in lock-step with the control-panel onboarding/registry models
    (nested ``git`` and ``iac`` objects).
    """

    model_config = ConfigDict(extra="forbid")

    app_id: str = Field(..., min_length=1, description="Stable business identifier.")
    business_unit: str = Field(
        ..., min_length=1, description="Owning business unit (used for placeholder substitution)."
    )
    sub_app: str | None = Field(
        default=None,
        description="Optional sub-application name. Populates ``<sub-app>`` placeholder.",
    )
    primary_region: str = Field(..., min_length=1)
    dr_region: str = Field(..., min_length=1)
    rpo_hours: int = Field(
        ..., ge=0, description="Recovery Point Objective in hours."
    )
    approval_contacts: list[str] = Field(
        default_factory=list,
        description="Emails/aliases of default approvers for this app.",
    )
    git: GitConfig = Field(..., description="Git repository configuration.")
    iac: IaCConfig = Field(..., description="Infrastructure-as-Code configuration.")


class CoordinatorFlagsInput(BaseModel):
    """Flag overrides supplied on the invocation.

    These are merged with environment-variable defaults by the flag resolver
    (:mod:`app.coordination_agent.flags`, step S17).
    """

    model_config = ConfigDict(extra="allow")

    dry_run: bool | None = None
    infra_writes_enabled: bool | None = None


class StartDrInput(BaseModel):
    """``command='start_dr'`` — launch a new DR execution.

    The caller passes only the application identifier and the run-time choices
    (scenario + target region). The coordinator enriches the full
    :class:`AppRegistry` from the ``dr-application-registry`` table and computes
    the MRDR plan S3 URI by convention (``{PLANS_BUCKET}/{app_id}/mrdr-plan.xlsx``).
    """

    model_config = ConfigDict(extra="forbid")

    command: Literal["start_dr"]
    execution_id: str = Field(
        ...,
        min_length=1,
        description=(
            "Caller-generated UUID. Replay-safe: if the coordinator sees this "
            "id already in DDB, the call is treated as a continue_dr."
        ),
    )
    app_id: str = Field(
        ...,
        min_length=1,
        description="Registered application identifier; used to enrich from the registry table.",
    )
    scenario: Scenario = Field(..., description="Scenario filter for the MRDR plan.")
    target_region: str = Field(
        ...,
        min_length=1,
        description=(
            "Region the user is failing over/back TO for this run. Selected at "
            "invocation time because the app's current active region is not "
            "assumed. The coordinator infers direction by comparing against the "
            "registry's primary/dr region."
        ),
    )
    flags: CoordinatorFlagsInput = Field(
        default_factory=CoordinatorFlagsInput,
        description="Flag overrides for this execution.",
    )


class ApprovalDecision(BaseModel):
    """A single approval decision supplied on a ``continue_dr`` call."""

    model_config = ConfigDict(extra="forbid")

    approval_id: str = Field(..., min_length=1)
    decision: Literal["approved", "rejected"] = Field(
        ..., description="Human's decision."
    )
    decided_by: str = Field(..., min_length=1, description="Alias of the human approver.")
    reason: str | None = Field(
        default=None, description="Optional free-form explanation."
    )


class ChunkInput(BaseModel):
    """Per-chunk inputs threaded in by the controller on ``continue_dr``.

    Kept as a dedicated model (rather than inlining fields on
    :class:`ContinueDrInput`) so future chunk-local directives (e.g.
    ``abort_after_stage``, ``inject_task_result``) have an obvious home.
    """

    model_config = ConfigDict(extra="forbid")

    approval_decision: ApprovalDecision | None = Field(
        default=None,
        description=(
            "Decision to apply before task iteration starts. The coordinator "
            "records the decision on the DDB approval row, transitions the "
            "gated task accordingly, and then runs the chunk as normal."
        ),
    )


class ContinueDrInput(BaseModel):
    """``command='continue_dr'`` — resume a paused execution."""

    model_config = ConfigDict(extra="forbid")

    command: Literal["continue_dr"]
    execution_id: str = Field(..., min_length=1)
    chunk_input: ChunkInput | None = Field(
        default=None,
        description=(
            "Controller-supplied directives for this chunk. Currently only "
            "carries an optional approval decision (see :class:`ChunkInput`)."
        ),
    )
    # Backwards-compatibility: the v1 schema placed approval_decision at the
    # top level. Accept the field, but migrate it into ``chunk_input`` during
    # validation so downstream code only has to read one place.
    approval_decision: ApprovalDecision | None = Field(
        default=None,
        description=(
            "Deprecated: prefer ``chunk_input.approval_decision``. When both "
            "are supplied, ``chunk_input.approval_decision`` wins."
        ),
        deprecated=True,
    )
    flags: CoordinatorFlagsInput = Field(
        default_factory=CoordinatorFlagsInput,
        description="Flag overrides for the resumed execution.",
    )

    @model_validator(mode="after")
    def _consolidate_approval_decision(self) -> "ContinueDrInput":
        """Merge legacy top-level ``approval_decision`` into ``chunk_input``.

        The coordinator's bootstrap only reads ``chunk_input.approval_decision``
        — this keeps the code path single even when CLI callers haven't
        migrated yet.
        """
        if self.approval_decision is None:
            return self
        if self.chunk_input is None:
            self.chunk_input = ChunkInput(approval_decision=self.approval_decision)
        elif self.chunk_input.approval_decision is None:
            self.chunk_input.approval_decision = self.approval_decision
        # else: chunk_input wins — leave it alone.
        return self


CoordinatorPayload = Annotated[
    StartDrInput | ContinueDrInput,
    Field(discriminator="command"),
]
"""Discriminated union of the coordinator's entrypoint payloads.

Use ``pydantic.TypeAdapter(CoordinatorPayload).validate_python(payload)`` to parse
an incoming dict into the correct concrete type.
"""


__all__ = [
    "AppRegistry",
    "ApprovalDecision",
    "ChunkInput",
    "ContinueDrInput",
    "CoordinatorFlagsInput",
    "CoordinatorPayload",
    "GitConfig",
    "GitProvider",
    "IaCConfig",
    "IaCProvider",
    "Scenario",
    "StartDrInput",
]
