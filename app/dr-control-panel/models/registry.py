"""Pydantic models for the Application Registry.

Aligned with the coordinator agent's new payload schema,
plus control-panel-specific fields (current_state, last_failover).
"""

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel


class GitConfigEntry(BaseModel):
    """Git configuration stored in the registry."""

    git_provider: Literal["github", "gitlab", "ado"]
    primary_repo: str
    dr_repo: Optional[str] = None
    git_org: Optional[str] = None
    gitlab_base_url: Optional[str] = None
    ado_project: Optional[str] = None


class IaCConfigEntry(BaseModel):
    """Infrastructure-as-Code configuration stored in the registry."""

    iac_provider: Literal["cf", "terraform", "cdk", "terraform_cloud"]
    tf_organization: Optional[str] = None
    primary_location: str
    secondary_location: Optional[str] = None


class AppRegistryEntry(BaseModel):
    """Represents an application entry in the DR Application Registry DynamoDB table.

    Each entry contains the metadata needed to manage DR workflows for a single
    application, including Git and IaC configuration, region mapping, and
    approval contacts.
    """

    app_id: str
    business_unit: Optional[str] = None
    sub_app: Optional[str] = None
    primary_region: str
    dr_region: str
    rpo_hours: float
    approval_contacts: list[str] = []

    # Nested configuration
    git: Optional[GitConfigEntry] = None
    iac: Optional[IaCConfigEntry] = None

    # Control-panel metadata
    last_failover: Optional[datetime] = None
    current_state: Literal[
        "primary_active",
        "dr_active",
        "failover_in_progress",
        "failback_in_progress",
    ] = "primary_active"
    created_at: Optional[str] = None  # ISO 8601 UTC timestamp

    # Legacy fields (backward compat with old entries)
    tf_organization: Optional[str] = None
    tf_workspace: Optional[str] = None
    dr_tf_workspace: Optional[str] = None
    primary_repo: Optional[str] = None
    dr_repo: Optional[str] = None
