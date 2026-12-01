#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
#
# register_cognito_user.sh — provision an operator for the DR Control Panel.
#
# Self-registration is disabled on the control panel's Cognito user pool, so
# operators must be created explicitly by an administrator. Run this after
# `terraform apply` (and before testing the UI) for each person who needs access.
#
# It creates the user (Cognito emails them a temporary password to set on first
# login) and adds them to a role group. Roles map to the app's authorization
# model: "admin" bypasses the per-application approval_contacts check;
# "operator"/"viewer" are ordinary roles.
#
# Usage:
#   scripts/register_cognito_user.sh --email alice@example.com [options]
#
# Options:
#   --email EMAIL              (required) the user's email (also the username)
#   --name NAME                display name (defaults to the email)
#   --group ROLE               admin | operator | viewer   (default: operator)
#   --user-pool-id ID          Cognito user pool id; if omitted, read from
#                              `terraform output -raw cp_cognito_user_pool_id`
#   --region REGION            AWS region (default: $AWS_REGION or eu-central-1)
#   --terraform-dir DIR        where to read the TF output (default: infra/resources)
#   --temporary-password PW    set a specific temp password instead of a generated one
#
# Requires: awscli v2, and (when --user-pool-id is omitted) terraform.

set -euo pipefail

EMAIL=""
NAME=""
GROUP="operator"
USER_POOL_ID=""
REGION="${AWS_REGION:-eu-central-1}"
TF_DIR="infra/resources"
TEMP_PASSWORD=""

die() { echo "error: $*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --email)              EMAIL="$2"; shift 2 ;;
    --name)               NAME="$2"; shift 2 ;;
    --group)              GROUP="$2"; shift 2 ;;
    --user-pool-id)       USER_POOL_ID="$2"; shift 2 ;;
    --region)             REGION="$2"; shift 2 ;;
    --terraform-dir)      TF_DIR="$2"; shift 2 ;;
    --temporary-password) TEMP_PASSWORD="$2"; shift 2 ;;
    -h|--help)            grep '^#' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *)                    die "unknown argument: $1" ;;
  esac
done

[[ -n "$EMAIL" ]] || die "--email is required (see --help)"
[[ "$GROUP" =~ ^(admin|operator|viewer)$ ]] || die "--group must be admin, operator or viewer"
[[ -n "$NAME" ]] || NAME="$EMAIL"

command -v aws >/dev/null 2>&1 || die "awscli not found on PATH"

# Resolve the user pool id from Terraform output if not supplied.
if [[ -z "$USER_POOL_ID" ]]; then
  command -v terraform >/dev/null 2>&1 || die "terraform not found; pass --user-pool-id explicitly"
  USER_POOL_ID="$(terraform -chdir="$TF_DIR" output -raw cp_cognito_user_pool_id 2>/dev/null || true)"
  [[ -n "$USER_POOL_ID" ]] || die "could not read cp_cognito_user_pool_id from '$TF_DIR'. Is the control panel deployed with HTTPS? Pass --user-pool-id explicitly."
fi

echo "Registering ${EMAIL} (role: ${GROUP}) in user pool ${USER_POOL_ID} [${REGION}]..."

create_args=(
  --user-pool-id "$USER_POOL_ID"
  --username "$EMAIL"
  --user-attributes "Name=email,Value=${EMAIL}" "Name=email_verified,Value=true" "Name=name,Value=${NAME}"
  --desired-delivery-mediums EMAIL
  --region "$REGION"
)
if [[ -n "$TEMP_PASSWORD" ]]; then
  create_args+=(--temporary-password "$TEMP_PASSWORD" --message-action SUPPRESS)
fi

aws cognito-idp admin-create-user "${create_args[@]}" >/dev/null

aws cognito-idp admin-add-user-to-group \
  --user-pool-id "$USER_POOL_ID" \
  --username "$EMAIL" \
  --group-name "$GROUP" \
  --region "$REGION"

echo "Done. ${EMAIL} created and added to the '${GROUP}' group."
if [[ -n "$TEMP_PASSWORD" ]]; then
  echo "Temporary password was set explicitly (message suppressed). The user must change it on first login."
else
  echo "Cognito has emailed ${EMAIL} a temporary password to set on first login."
fi
