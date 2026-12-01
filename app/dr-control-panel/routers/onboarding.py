"""Onboarding router — self-service application registration.

Provides the form page and submission endpoint for registering new applications
into the DR Application Registry. Implements the upload-then-write pattern:
validate -> S3 upload -> verify -> DDB write, with compensating S3 delete on
DynamoDB failure.

Schema: flat top-level (app_id, primary_region, dr_region, rpo_hours) +
nested git{} and iac{} objects.
"""

import logging
import os

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from pydantic import ValidationError

from middleware.auth import User, require_auth
from models.onboarding import DuplicateApplicationError, GitConfig, IaCConfig, OnboardingForm
from models.registry import AppRegistryEntry, GitConfigEntry, IaCConfigEntry
from services.dynamo_service import DynamoService
from services.retry import create_application_with_retry
from services.s3_service import S3Service
from template_engine import templates

logger = logging.getLogger(__name__)

router = APIRouter(tags=["onboarding"])

dynamo_service = DynamoService()
s3_service = S3Service()

# Maximum allowed file size: 10 MB
MAX_FILE_SIZE_BYTES = 10 * 1024 * 1024

# Allowed file extensions for MRDR plan uploads
ALLOWED_EXTENSIONS = {".xlsx"}


def _build_form_data(form_values: dict) -> dict:
    """Build form_data dict for error template re-population."""
    return form_values


@router.get("/onboarding", response_class=HTMLResponse)
async def onboarding_page(request: Request, user: User = Depends(require_auth)):
    """Render the onboarding form page."""
    return templates.TemplateResponse(
        "pages/onboarding.html",
        {"request": request, "user": user},
    )


@router.post("/onboarding/submit", response_class=HTMLResponse)
async def submit_onboarding(
    request: Request,
    user: User = Depends(require_auth),
):
    """Process the onboarding form submission.

    Accepts multipart/form-data with form fields and an MRDR plan file.
    Orchestrates: validate -> S3 upload -> verify -> DDB write.
    """
    form = await request.form()

    # --- Extract top-level fields ---
    app_id = (form.get("app_id") or "").strip()
    business_unit = (form.get("business_unit") or "").strip()
    sub_app = (form.get("sub_app") or "").strip() or None
    primary_region = (form.get("primary_region") or "").strip()
    dr_region = (form.get("dr_region") or "").strip()
    rpo_hours_raw = (form.get("rpo_hours") or "").strip()

    # --- Extract git fields ---
    git_provider = (form.get("git_provider") or "").strip()
    git_primary_repo = (form.get("git_primary_repo") or "").strip()
    git_dr_repo = (form.get("git_dr_repo") or "").strip() or None
    git_org = (form.get("git_org") or "").strip() or None
    gitlab_base_url = (form.get("gitlab_base_url") or "").strip() or None
    ado_project = (form.get("ado_project") or "").strip() or None

    # --- Extract iac fields ---
    iac_provider = (form.get("iac_provider") or "").strip()
    tf_organization = (form.get("tf_organization") or "").strip() or None
    iac_primary_location = (form.get("iac_primary_location") or "").strip()
    iac_secondary_location = (form.get("iac_secondary_location") or "").strip() or None

    # --- Extract contacts ---
    approval_contacts_raw = form.getlist("approval_contacts")
    approval_contacts = [
        email.strip()
        for email in approval_contacts_raw
        if email and email.strip()
    ]

    # Parse rpo_hours
    try:
        rpo_hours = int(rpo_hours_raw) if rpo_hours_raw else 0
    except (ValueError, TypeError):
        rpo_hours = 0

    # Get the uploaded file
    mrdr_plan = form.get("mrdr_plan")

    # Build form_data for error re-population
    form_data = {
        "app_id": app_id,
        "business_unit": business_unit,
        "sub_app": sub_app,
        "primary_region": primary_region,
        "dr_region": dr_region,
        "rpo_hours": rpo_hours_raw,
        "git_provider": git_provider,
        "git_primary_repo": git_primary_repo,
        "git_dr_repo": git_dr_repo,
        "git_org": git_org,
        "gitlab_base_url": gitlab_base_url,
        "ado_project": ado_project,
        "iac_provider": iac_provider,
        "tf_organization": tf_organization,
        "iac_primary_location": iac_primary_location,
        "iac_secondary_location": iac_secondary_location,
        "approval_contacts": approval_contacts,
    }

    # --- File validation ---
    file_errors: dict[str, str] = {}

    if mrdr_plan is None or not hasattr(mrdr_plan, "filename") or not mrdr_plan.filename:
        file_errors["mrdr_plan"] = "MRDR plan file is required."
    else:
        filename = mrdr_plan.filename
        _, ext = os.path.splitext(filename)
        if ext.lower() not in ALLOWED_EXTENSIONS:
            file_errors["mrdr_plan"] = (
                "Invalid file type. Only .xlsx files are accepted."
            )

    # --- Server-side validation via Pydantic ---
    field_errors: dict[str, str] = {}

    try:
        validated_form = OnboardingForm(
            app_id=app_id,
            business_unit=business_unit,
            sub_app=sub_app,
            primary_region=primary_region,
            dr_region=dr_region,
            rpo_hours=rpo_hours,
            approval_contacts=approval_contacts,
            git=GitConfig(
                git_provider=git_provider or "github",  # type: ignore[arg-type]
                primary_repo=git_primary_repo,
                dr_repo=git_dr_repo,
                git_org=git_org,
                gitlab_base_url=gitlab_base_url,
                ado_project=ado_project,
            ),
            iac=IaCConfig(
                iac_provider=iac_provider or "terraform",  # type: ignore[arg-type]
                tf_organization=tf_organization,
                primary_location=iac_primary_location,
                secondary_location=iac_secondary_location,
            ),
        )
    except ValidationError as exc:
        for error in exc.errors():
            loc = error.get("loc", ())
            # Build a field name from the error location
            # e.g. ("git", "git_org") -> "git_org", ("iac", "tf_organization") -> "tf_organization"
            if len(loc) >= 2:
                field_name = str(loc[-1])
            elif len(loc) == 1:
                field_name = str(loc[0])
            else:
                field_name = "form"
            msg = error.get("msg", "Invalid value")
            field_errors[field_name] = msg

    # Merge file errors
    field_errors.update(file_errors)

    # Return validation errors if any
    if field_errors:
        return templates.TemplateResponse(
            "partials/onboarding_errors.html",
            {"request": request, "errors": field_errors, "form_data": form_data},
            status_code=422,
        )

    # --- Read file content and validate size ---
    file_content = await mrdr_plan.read()

    if len(file_content) > MAX_FILE_SIZE_BYTES:
        field_errors["mrdr_plan"] = (
            f"File exceeds the maximum allowed size of 10 MB "
            f"({len(file_content) / (1024 * 1024):.1f} MB uploaded)."
        )
        return templates.TemplateResponse(
            "partials/onboarding_errors.html",
            {"request": request, "errors": field_errors, "form_data": form_data},
            status_code=422,
        )

    # --- S3 Upload ---
    content_type = mrdr_plan.content_type or (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

    try:
        await s3_service.upload_mrdr_plan(
            app_id=validated_form.app_id,
            file_content=file_content,
            content_type=content_type,
        )
    except Exception as exc:
        logger.error(
            "S3 upload failed during onboarding",
            extra={
                "user": user.email,
                "app_id": validated_form.app_id,
                "action": "onboarding_s3_upload",
                "error": str(exc),
            },
            exc_info=True,
        )
        return templates.TemplateResponse(
            "partials/onboarding_errors.html",
            {
                "request": request,
                "errors": {"mrdr_plan": "Plan upload failed. Please retry."},
                "form_data": form_data,
            },
            status_code=500,
        )

    # --- Verify S3 upload ---
    try:
        upload_verified = await s3_service.verify_upload(validated_form.app_id)
    except Exception as exc:
        logger.error(
            "S3 verification failed during onboarding",
            extra={
                "user": user.email,
                "app_id": validated_form.app_id,
                "action": "onboarding_s3_verify",
                "error": str(exc),
            },
            exc_info=True,
        )
        upload_verified = False

    if not upload_verified:
        try:
            await s3_service.delete_mrdr_plan(validated_form.app_id)
        except Exception:
            pass

        return templates.TemplateResponse(
            "partials/onboarding_errors.html",
            {
                "request": request,
                "errors": {"mrdr_plan": "Plan upload could not be verified. Please retry."},
                "form_data": form_data,
            },
            status_code=500,
        )

    # --- DynamoDB Write ---
    entry = AppRegistryEntry(
        app_id=validated_form.app_id,
        business_unit=validated_form.business_unit,
        sub_app=validated_form.sub_app,
        primary_region=validated_form.primary_region,
        dr_region=validated_form.dr_region,
        rpo_hours=validated_form.rpo_hours,
        approval_contacts=validated_form.approval_contacts,
        git=GitConfigEntry(
            git_provider=validated_form.git.git_provider,
            primary_repo=validated_form.git.primary_repo,
            dr_repo=validated_form.git.dr_repo,
            git_org=validated_form.git.git_org,
            gitlab_base_url=validated_form.git.gitlab_base_url,
            ado_project=validated_form.git.ado_project,
        ),
        iac=IaCConfigEntry(
            iac_provider=validated_form.iac.iac_provider,
            tf_organization=validated_form.iac.tf_organization,
            primary_location=validated_form.iac.primary_location,
            secondary_location=validated_form.iac.secondary_location,
        ),
        current_state="primary_active",
    )

    try:
        await create_application_with_retry(dynamo_service, entry)
    except DuplicateApplicationError:
        try:
            await s3_service.delete_mrdr_plan(validated_form.app_id)
        except Exception:
            pass

        return templates.TemplateResponse(
            "partials/onboarding_errors.html",
            {
                "request": request,
                "errors": {
                    "app_id": (
                        f"Application ID '{validated_form.app_id}' is already "
                        f"registered. Please choose a different identifier."
                    ),
                },
                "form_data": form_data,
            },
            status_code=409,
        )
    except Exception as exc:
        logger.error(
            "DynamoDB write failed during onboarding, performing compensating S3 delete",
            extra={
                "user": user.email,
                "app_id": validated_form.app_id,
                "action": "onboarding_ddb_write",
                "error": str(exc),
            },
            exc_info=True,
        )

        try:
            await s3_service.delete_mrdr_plan(validated_form.app_id)
        except Exception as cleanup_exc:
            logger.error(
                "Compensating S3 delete failed",
                extra={
                    "user": user.email,
                    "app_id": validated_form.app_id,
                    "action": "onboarding_compensating_delete",
                    "error": str(cleanup_exc),
                },
                exc_info=True,
            )

        return templates.TemplateResponse(
            "partials/onboarding_errors.html",
            {
                "request": request,
                "errors": {
                    "form": "Failed to save application registration. Please retry in a few moments.",
                },
                "form_data": form_data,
            },
            status_code=500,
        )

    # --- Success ---
    logger.info(
        "Application onboarded successfully",
        extra={
            "user": user.email,
            "app_id": validated_form.app_id,
            "action": "onboarding_success",
        },
    )

    try:
        applications = await dynamo_service.get_applications()
    except Exception:
        applications = []

    return templates.TemplateResponse(
        "partials/onboarding_success.html",
        {
            "request": request,
            "app_id": validated_form.app_id,
            "applications": applications,
        },
    )
