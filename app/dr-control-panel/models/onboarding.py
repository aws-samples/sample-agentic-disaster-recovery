"""Pydantic validation models for the Project Onboarding form.

Validates all user-submitted fields before persisting to DynamoDB
and uploading the MRDR plan to S3.

Schema aligns with the coordinator agent's expected payload:
- Top-level: app_id, primary_region, dr_region, rpo_hours
- Nested: git{}, iac{}
"""

import re
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

AWS_REGION_PATTERN = re.compile(r"^[a-z]{2,}-[a-z]+-\d+$")
APP_ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9\-_]{0,63}$")
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# --- Nested models ---


class GitConfig(BaseModel):
    """Git repository configuration for the application."""

    git_provider: Literal["github", "gitlab", "ado"]
    primary_repo: str = Field(..., min_length=1, max_length=256)
    dr_repo: Optional[str] = Field(default=None, max_length=256)
    git_org: Optional[str] = Field(default=None, max_length=128)
    gitlab_base_url: Optional[str] = Field(default=None, max_length=512)
    ado_project: Optional[str] = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def validate_provider_fields(self) -> "GitConfig":
        """Ensure provider-specific fields are populated."""
        if self.git_provider == "github" and not self.git_org:
            raise ValueError("git_org is required when git_provider is 'github'")
        if self.git_provider == "gitlab" and not self.gitlab_base_url:
            raise ValueError(
                "gitlab_base_url is required when git_provider is 'gitlab'"
            )
        if self.git_provider == "ado":
            if not self.git_org:
                raise ValueError("git_org is required when git_provider is 'ado'")
            if not self.ado_project:
                raise ValueError(
                    "ado_project is required when git_provider is 'ado'"
                )
        return self


class IaCConfig(BaseModel):
    """Infrastructure-as-Code configuration for the application."""

    iac_provider: Literal["cf", "terraform", "cdk", "terraform_cloud"]
    tf_organization: Optional[str] = Field(default=None, max_length=128)
    primary_location: str = Field(..., min_length=1, max_length=512)
    secondary_location: Optional[str] = Field(default=None, max_length=512)

    @model_validator(mode="after")
    def validate_provider_fields(self) -> "IaCConfig":
        """Ensure provider-specific fields are populated."""
        if self.iac_provider == "terraform_cloud" and not self.tf_organization:
            raise ValueError(
                "tf_organization is required when iac_provider is 'terraform_cloud'"
            )
        return self


# --- Main form model ---


class OnboardingForm(BaseModel):
    """Validation model for the onboarding form submission.

    Enforces field constraints for the new coordinator agent schema.
    """

    # Top-level fields
    app_id: str = Field(..., min_length=1, max_length=64)
    business_unit: str = Field(..., min_length=1, max_length=128)
    sub_app: Optional[str] = Field(default=None, max_length=128)
    primary_region: str = Field(..., min_length=1)
    dr_region: str = Field(..., min_length=1)
    rpo_hours: int = Field(..., ge=1, le=8760)
    approval_contacts: list[str] = Field(default_factory=list, max_length=20)

    # Nested config
    git: GitConfig
    iac: IaCConfig

    @field_validator("app_id")
    @classmethod
    def validate_app_id(cls, v: str) -> str:
        if not APP_ID_PATTERN.match(v):
            raise ValueError(
                "app_id must start with a lowercase alphanumeric character "
                "and contain only lowercase alphanumeric characters, hyphens, "
                "and underscores"
            )
        return v

    @field_validator("primary_region", "dr_region")
    @classmethod
    def validate_region(cls, v: str) -> str:
        if not AWS_REGION_PATTERN.match(v):
            raise ValueError(f"Invalid AWS region format: {v}")
        return v

    @field_validator("approval_contacts")
    @classmethod
    def validate_contacts(cls, v: list[str]) -> list[str]:
        for email in v:
            if not EMAIL_PATTERN.match(email):
                raise ValueError(f"Invalid email format: {email}")
        if len(v) > 20:
            raise ValueError("Maximum 20 approval contacts allowed")
        return v

    @model_validator(mode="after")
    def regions_must_differ(self) -> "OnboardingForm":
        if self.primary_region == self.dr_region:
            raise ValueError("primary_region and dr_region must be different")
        return self


class DuplicateApplicationError(Exception):
    """Raised when attempting to register an app_id that already exists."""

    def __init__(self, app_id: str):
        self.app_id = app_id
        super().__init__(f"Application already registered: {app_id}")
