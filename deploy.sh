#!/bin/bash

# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

# Single-command deploy for the Agentic Disaster Recovery platform.
#
# On first run this prompts for Terraform variables and writes them to
# infra/resources/var.tfvars. On subsequent runs it reuses that file.
# It then packages the agent runtimes, (optionally) builds & pushes the
# Control Panel UI image to ECR, and runs terraform apply.
#
# Usage:
#   ./deploy.sh                  # generate/reuse vars, package, build UI, apply
#   ./deploy.sh --plan-only      # everything up to plan (no apply)
#   ./deploy.sh --skip-package   # skip agent packaging, just terraform
#   ./deploy.sh --reconfigure    # re-prompt and overwrite var.tfvars
#
# Prerequisites:
#   - AWS CLI v2 authenticated to the target account
#   - Terraform CLI, Python 3.13
#   - Docker (only if deploying the Control Panel UI)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INFRA_DIR="$SCRIPT_DIR/infra/resources"
APP_DIR="$SCRIPT_DIR/app"
UI_DIR="$APP_DIR/dr-control-panel"
TFVARS="$INFRA_DIR/var.tfvars"

AGENTS=(readiness_agent coordination_agent infra_agent code_agent)

# Container CLI for building/pushing the UI image (docker by default; set
# CONTAINER_CLI=finch to use Amazon finch, or any docker-compatible CLI).
CONTAINER_CLI="${CONTAINER_CLI:-docker}"

PLAN_ONLY=false
SKIP_PACKAGE=false
RECONFIGURE=false
DESTROY=false

for arg in "$@"; do
  case $arg in
    --plan-only) PLAN_ONLY=true ;;
    --skip-package) SKIP_PACKAGE=true ;;
    --reconfigure) RECONFIGURE=true ;;
    --destroy) DESTROY=true ;;
    *) echo "Unknown arg: $arg"; exit 1 ;;
  esac
done

# -- Prompt helpers --------------------------------------------------------------------

prompt_default() { # message default -> value (echoed)
  local msg="$1" def="$2" ans
  read -rp "  $msg [$def]: " ans
  echo "${ans:-$def}"
}

prompt_required() { # message -> non-empty value (echoed)
  local msg="$1" ans=""
  while [ -z "$ans" ]; do
    read -rp "  $msg: " ans
    [ -z "$ans" ] && echo "    (required)" >&2
  done
  echo "$ans"
}

prompt_secret() { # message -> non-empty secret (echoed)
  local msg="$1" ans=""
  while [ -z "$ans" ]; do
    read -rsp "  $msg: " ans; echo >&2
    [ -z "$ans" ] && echo "    (required)" >&2
  done
  echo "$ans"
}

prompt_yes_no() { # message default(y/n) -> true/false
  local msg="$1" def="$2" ans
  read -rp "  $msg ($([ "$def" = y ] && echo 'Y/n' || echo 'y/N')): " ans
  ans="${ans:-$def}"
  case "$ans" in [Yy]*) echo true ;; *) echo false ;; esac
}

csv_to_hcl_list() { # "a, b ,c" -> ["a", "b", "c"]
  local csv="$1" out="" item
  IFS=',' read -ra parts <<< "$csv"
  for item in "${parts[@]}"; do
    item="$(echo "$item" | xargs)" # trim
    [ -z "$item" ] && continue
    out="$out\"$item\", "
  done
  echo "[${out%, }]"
}

tfvar_get() { # key -> value (unquoted string scalars)
  grep -E "^[[:space:]]*$1[[:space:]]*=" "$TFVARS" 2>/dev/null | head -1 \
    | sed -E 's/^[^=]*=[[:space:]]*//; s/^"//; s/"[[:space:]]*$//'
}

# -- State backend bootstrap -----------------------------------------------------------
# The terraform backend is partial (see terraform.tf). We create a per-account
# state bucket `agentic-dr-tf-state-<account_id>` in the target region and pass
# it to `terraform init` via -backend-config.

STATE_KEY="terraform.tfstate"

ensure_state_bucket() { # $1 = bucket, $2 = region
  local bucket="$1" region="$2"
  if aws s3api head-bucket --bucket "$bucket" 2>/dev/null; then
    echo "  State bucket $bucket already exists"
    return
  fi
  echo "  Creating state bucket $bucket in $region..."
  if [ "$region" = "us-east-1" ]; then
    aws s3api create-bucket --bucket "$bucket" --region "$region" >/dev/null
  else
    aws s3api create-bucket --bucket "$bucket" --region "$region" \
      --create-bucket-configuration LocationConstraint="$region" >/dev/null
  fi
  aws s3api put-bucket-versioning --bucket "$bucket" \
    --versioning-configuration Status=Enabled
  aws s3api put-bucket-encryption --bucket "$bucket" \
    --server-side-encryption-configuration \
    '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]}'
  aws s3api put-public-access-block --bucket "$bucket" \
    --public-access-block-configuration \
    BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
  # HTTPS-only bucket policy (Palisade insecure_transport control)
  aws s3api put-bucket-policy --bucket "$bucket" --policy "$(cat <<POLICY
{
  "Version": "2012-10-17",
  "Statement": [{
    "Sid": "DenyInsecureTransport",
    "Effect": "Deny",
    "Principal": "*",
    "Action": "s3:*",
    "Resource": ["arn:aws:s3:::$bucket", "arn:aws:s3:::$bucket/*"],
    "Condition": {"Bool": {"aws:SecureTransport": "false"}}
  }]
}
POLICY
)"
  echo "  State bucket ready (versioning + SSE + public-access-block + TLS-only)"
}

tf_init() { # $1 = bucket, $2 = region
  terraform init -input=false -reconfigure \
    -backend-config="bucket=$1" \
    -backend-config="key=$STATE_KEY" \
    -backend-config="region=$2" \
    -backend-config="encrypt=true"
}

# -- Generate var.tfvars (first run or --reconfigure) ----------------------------------

if [ ! -f "$TFVARS" ] || [ "$RECONFIGURE" = true ]; then
  echo "=== Configure deployment variables ==="
  echo "Writing to $TFVARS (gitignored). Press enter to accept defaults."
  echo ""

  TARGET_REGION=$(prompt_default "AWS region" "eu-central-1")
  PROJECT_NAME=$(prompt_default "Project name (tag + resource prefix)" "agenticdr")

  echo ""
  echo "  -- Code Agent git access --"
  GIT_PROVIDER=$(prompt_default "Git provider (github|ado|gitlab)" "gitlab")
  GIT_TOKEN=$(prompt_secret "Git personal access token")
  GITHUB_OWNER=""; ADO_ORG=""; ADO_PROJECT=""; GITLAB_BASE_URL="https://gitlab.example.com"
  case "$GIT_PROVIDER" in
    github) GITHUB_OWNER=$(prompt_required "GitHub owner/org") ;;
    ado)    ADO_ORG=$(prompt_required "Azure DevOps org"); ADO_PROJECT=$(prompt_required "Azure DevOps project") ;;
    gitlab) GITLAB_BASE_URL=$(prompt_default "GitLab base URL" "https://gitlab.example.com") ;;
  esac

  echo ""
  echo "  -- Terraform Cloud (optional; enter to skip) --"
  read -rsp "  Terraform Cloud API token [skip]: " TFC_TOKEN; echo
  TFC_TOKEN="${TFC_TOKEN:-placeholder-not-configured}"

  echo ""
  echo "  -- Behaviour toggles --"
  INFRA_WRITES=$(prompt_yes_no "Enable infra agent write operations?" n)
  DRY_RUN=$(prompt_yes_no "Enable dry-run mode (no sub-agent calls)?" n)

  echo ""
  echo "  -- Control Panel UI (ECS Fargate + ALB + ECR, Cognito auth) --"
  CP_ENABLED=$(prompt_yes_no "Deploy the Control Panel UI?" n)
  CP_VPC_ID=""; CP_VPC_CIDR="10.0.0.0/16"; CP_PUB="[]"; CP_PRIV="[]"
  CP_CERT=""; CP_ALLOWED="[]"; CP_COUNT="2"
  CP_COGNITO_PREFIX=""; CP_BASE_URL=""; CP_CREATE_NET=false
  if [ "$CP_ENABLED" = true ]; then
    CP_CREATE_NET=$(prompt_yes_no "Create a VPC for the UI (test/demo; otherwise bring your own)?" n)
    if [ "$CP_CREATE_NET" = true ]; then
      CP_VPC_CIDR=$(prompt_default "VPC CIDR to create" "10.0.0.0/16")
    else
      CP_VPC_ID=$(prompt_required "VPC ID for the UI")
      CP_VPC_CIDR=$(prompt_default "VPC CIDR" "10.0.0.0/16")
      CP_PUB=$(csv_to_hcl_list "$(prompt_required "Public subnet IDs (comma-separated, for ALB)")")
      CP_PRIV=$(csv_to_hcl_list "$(prompt_required "Private subnet IDs (comma-separated, for ECS tasks)")")
    fi
    CP_CERT=$(prompt_required "ACM certificate ARN (HTTPS — required for Cognito; use scripts/create_selfsigned_acm.sh for a test cert)")
    # No permissive default: the UI triggers destructive DR ops, so require an
    # explicit operator CIDR allow-list (Cognito auth applies on top).
    CP_ALLOWED=$(csv_to_hcl_list "$(prompt_required "Allowed CIDRs for the ALB (e.g. 203.0.113.0/24 — your operator network/VPN, NOT 0.0.0.0/0)")")
    CP_COUNT=$(prompt_default "Number of Fargate tasks" "2")
    CP_COGNITO_PREFIX=$(prompt_default "Cognito hosted-UI domain prefix (globally unique)" "${PROJECT_NAME}-dr-cp")
    CP_BASE_URL=$(prompt_default "Public base URL (blank = use ALB DNS name)" "")
  fi

  umask 077
  cat > "$TFVARS" <<EOF
# Generated by deploy.sh on $(date -u +%Y-%m-%dT%H:%M:%SZ). Gitignored — safe for secrets.

target_region = "$TARGET_REGION"
project_name  = "$PROJECT_NAME"

git_provider    = "$GIT_PROVIDER"
git_token       = "$GIT_TOKEN"
github_owner    = "$GITHUB_OWNER"
ado_org         = "$ADO_ORG"
ado_project     = "$ADO_PROJECT"
gitlab_base_url = "$GITLAB_BASE_URL"

tfc_token = "$TFC_TOKEN"

infra_writes_enabled = "$INFRA_WRITES"
dry_run              = "$DRY_RUN"

cp_enabled               = $CP_ENABLED
cp_create_network        = $CP_CREATE_NET
cp_vpc_id                = "$CP_VPC_ID"
cp_vpc_cidr              = "$CP_VPC_CIDR"
cp_public_subnet_ids     = $CP_PUB
cp_private_subnet_ids    = $CP_PRIV
cp_certificate_arn       = "$CP_CERT"
cp_allowed_cidrs         = $CP_ALLOWED
cp_desired_count         = $CP_COUNT
cp_cognito_domain_prefix = "$CP_COGNITO_PREFIX"
cp_base_url              = "$CP_BASE_URL"
EOF
  echo ""
  echo "  Wrote $TFVARS"
else
  echo "=== Using existing $TFVARS (run with --reconfigure to change) ==="
fi

# Read back key values for downstream steps.
CP_ENABLED="$(tfvar_get cp_enabled)"; CP_ENABLED="${CP_ENABLED:-false}"
REGION="$(tfvar_get target_region)"; REGION="${REGION:-eu-central-1}"
PROJECT_NAME="$(tfvar_get project_name)"; PROJECT_NAME="${PROJECT_NAME:-agenticdr}"

# -- Preflight checks ------------------------------------------------------------------

echo ""
echo "=== Preflight checks ==="
command -v terraform &>/dev/null || { echo "ERROR: terraform not found on PATH"; exit 1; }
command -v aws &>/dev/null || { echo "ERROR: aws CLI not found on PATH"; exit 1; }
aws sts get-caller-identity &>/dev/null || { echo "ERROR: No valid AWS credentials. Run 'aws sso login' or export creds."; exit 1; }
if [ "$CP_ENABLED" = true ]; then
  command -v "$CONTAINER_CLI" &>/dev/null || { echo "ERROR: $CONTAINER_CLI required to build the Control Panel UI (cp_enabled=true)"; exit 1; }
  "$CONTAINER_CLI" info &>/dev/null || { echo "ERROR: $CONTAINER_CLI daemon not running"; exit 1; }
fi
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
STATE_BUCKET="agentic-dr-tf-state-${ACCOUNT}"

# State bucket is regional and long-lived; keep it independent of target_region.
# If it already exists, use its actual region; otherwise create it in the target region.
if aws s3api head-bucket --bucket "$STATE_BUCKET" 2>/dev/null; then
  STATE_REGION=$(aws s3api get-bucket-location --bucket "$STATE_BUCKET" --output text 2>/dev/null)
  { [ "$STATE_REGION" = "None" ] || [ -z "$STATE_REGION" ]; } && STATE_REGION="us-east-1"
else
  STATE_REGION="$REGION"
fi

echo "Account: $ACCOUNT | Region: $REGION | Control Panel: $CP_ENABLED"
echo "State bucket: $STATE_BUCKET ($STATE_REGION)"

# -- Terraform backend + init ----------------------------------------------------------

echo ""
echo "=== Terraform backend ==="
ensure_state_bucket "$STATE_BUCKET" "$STATE_REGION"
cd "$INFRA_DIR"
echo "  terraform init..."
tf_init "$STATE_BUCKET" "$STATE_REGION"

# -- Destroy (optional) ----------------------------------------------------------------

if [ "$DESTROY" = true ]; then
  echo ""
  echo "=== terraform destroy ==="
  terraform plan -destroy -input=false -var-file="$TFVARS"
  echo ""
  read -rp "  Type 'destroy' to tear down the resources above: " conf
  [ "$conf" = "destroy" ] || { echo "  Aborted."; exit 1; }
  terraform destroy -input=false -auto-approve -var-file="$TFVARS"
  echo "=== Destroy complete ==="
  exit 0
fi

# -- Package agents --------------------------------------------------------------------

if [ "$SKIP_PACKAGE" = false ]; then
  echo ""
  echo "=== Packaging agent runtimes ==="
  for agent in "${AGENTS[@]}"; do
    SCRIPT="$APP_DIR/$agent/package_for_s3.sh"
    if [ -f "$SCRIPT" ]; then
      echo "  Packaging $agent..."
      bash "$SCRIPT" --full
    else
      echo "  WARN: No package script for $agent — skipping"
    fi
  done
  ls -lh "$INFRA_DIR/artifacts/agents/"*.zip 2>/dev/null || echo "  (no zips found — check for errors above)"
fi

# -- Control Panel image: create ECR, build & push -------------------------------------

EXTRA_VARS=()
if [ "$CP_ENABLED" = true ]; then
  echo ""
  echo "=== Control Panel image ==="
  echo "  Ensuring ECR repository exists..."
  terraform apply -input=false -auto-approve -var-file="$TFVARS" \
    -target='aws_ecr_repository.control_panel[0]'

  ECR_URL=$(terraform output -raw control_panel_ecr_repository_url)
  IMAGE_TAG=$(date -u +%Y%m%d%H%M%S)
  echo "  Repository: $ECR_URL"
  echo "  Building image (linux/amd64) tag $IMAGE_TAG..."
  "$CONTAINER_CLI" build --platform linux/amd64 -t "$ECR_URL:$IMAGE_TAG" "$UI_DIR"

  echo "  Logging in to ECR and pushing..."
  aws ecr get-login-password --region "$REGION" \
    | "$CONTAINER_CLI" login --username AWS --password-stdin "${ECR_URL%%/*}"
  "$CONTAINER_CLI" push "$ECR_URL:$IMAGE_TAG"

  EXTRA_VARS+=(-var "cp_container_image=$ECR_URL:$IMAGE_TAG")
fi

# -- Terraform plan / apply ------------------------------------------------------------

echo ""
echo "  terraform plan..."
terraform plan -input=false -out=tfplan -var-file="$TFVARS" ${EXTRA_VARS[@]+"${EXTRA_VARS[@]}"}

if [ "$PLAN_ONLY" = true ]; then
  echo ""
  echo "Plan saved to $INFRA_DIR/tfplan"
  echo "Run 'cd $INFRA_DIR && terraform apply tfplan' to apply."
  exit 0
fi

echo ""
echo "  terraform apply..."
terraform apply tfplan
rm -f tfplan

# -- Post-deploy summary ---------------------------------------------------------------

echo ""
echo "=== Deploy complete ==="
echo "  Coordinator runtime ARN:"
terraform output -raw coordinator_agent_runtime_arn 2>/dev/null || echo "  (output not available)"
if [ "$CP_ENABLED" = true ]; then
  echo ""
  echo "  Control Panel URL:"
  terraform output -raw control_panel_url 2>/dev/null || echo "  (output not available)"
  echo ""
  echo "  Login is via Cognito (self-registration disabled). Register operators before testing:"
  echo "    scripts/register_cognito_user.sh --email you@example.com --group admin"
fi
echo ""
