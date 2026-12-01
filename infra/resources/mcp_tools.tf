# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

# --- call_aws_api tool ---

module "call_aws_api_tool" {
  source        = "../modules/lambda"
  function_name = "${var.project_name}-call-aws-api"
  handler_name  = "handler.lambda_handler"
  description   = "Read-only AWS API tool for DR readiness checks"
  resource_policy = data.aws_iam_policy_document.call_aws_api_policy.json
  runtime       = "python3.13"
  code_archive  = data.archive_file.call_aws_api_zip.output_path
  source_code_hash = data.archive_file.call_aws_api_zip.output_base64sha256
  memory_size   = 256

  environment_variables = {
    REGION = "${data.aws_region.current.name}"
  }
}

data "aws_iam_policy_document" "call_aws_api_policy" {
  #checkov:skip=CKV_AWS_356:All actions are read-only (Describe/List/Get) and the tool requires account-wide access to perform DR readiness checks.
  statement {
    effect = "Allow"
    actions = [
      "ec2:Describe*",
      "rds:Describe*",
      "rds:List*",
      "backup:Describe*",
      "backup:List*",
      "backup:Get*",
      "secretsmanager:Describe*",
      "secretsmanager:List*",
      "acm:Describe*",
      "acm:List*",
      "acm:Get*",
      "fsx:Describe*",
      "health:Describe*",
      "servicequotas:Get*",
      "servicequotas:List*",
      "ds:Describe*",
      "elasticloadbalancing:Describe*",
      "route53:List*",
      "route53:Get*",
    ]
    resources = ["*"]
  }
}

data "archive_file" "call_aws_api_zip" {
  type        = "zip"
  source_file = "${path.module}/../../app/call_aws_api_tool/handler.py"
  output_path = "${path.module}/artifacts/call_aws_api_tool.zip"
}

# --- call_tf_cloud_api tool ---

resource "aws_secretsmanager_secret" "tfc_token" { # nosemgrep: terraform.aws.security.aws-secretsmanager-secret-unencrypted.aws-secretsmanager-secret-unencrypted -- KMS encryption with a customer-managed key can be added for production
  #checkov:skip=CKV2_AWS_57:Rotation requires custom Lambda integration with Terraform Cloud token API. Automated rotation should be implemented as part of production hardening.
  #checkov:skip=CKV_AWS_149:Encryption with a customer-managed CMK should be added for production.
  name        = "${var.project_name}-tfc-api-token"
  description = "Terraform Cloud API token for read-only workspace access"
}

resource "aws_secretsmanager_secret_version" "tfc_token" {
  secret_id     = aws_secretsmanager_secret.tfc_token.id
  secret_string = var.tfc_token
}

module "call_tf_cloud_api_tool" {
  source           = "../modules/lambda"
  function_name    = "${var.project_name}-call-tf-cloud-api"
  handler_name     = "handler.lambda_handler"
  description      = "Read-only Terraform Cloud API tool for DR readiness checks"
  resource_policy  = data.aws_iam_policy_document.call_tf_cloud_api_policy.json
  runtime          = "python3.13"
  code_archive     = data.archive_file.call_tf_cloud_api_zip.output_path
  source_code_hash = data.archive_file.call_tf_cloud_api_zip.output_base64sha256
  memory_size      = 256

  environment_variables = {
    REGION             = "${data.aws_region.current.name}"
    TFC_TOKEN_SECRET_ARN = aws_secretsmanager_secret.tfc_token.arn
  }
}

data "aws_iam_policy_document" "call_tf_cloud_api_policy" {
  #checkov:skip=CKV_AWS_356:S3 read + KMS decrypt target customer-owned remote-state buckets whose names/CMKs are not known at deploy time; scoped to read-only actions.
  statement {
    sid    = "TfcToken"
    effect = "Allow"
    actions = [
      "secretsmanager:GetSecretValue",
    ]
    resources = [
      aws_secretsmanager_secret.tfc_token.arn,
    ]
  }

  # Read-only access to Terraform state stored in an S3 remote-state backend
  # (alternative to Terraform Cloud). State bucket names are customer-specific
  # and not known at deploy time, so the resource scope is account-wide but the
  # actions are strictly read-only.
  statement {
    sid    = "S3RemoteStateRead"
    effect = "Allow"
    actions = [
      "s3:GetObject",
      "s3:GetObjectVersion",
      "s3:ListBucket",
      "s3:GetBucketLocation",
    ]
    resources = ["*"]
  }

  # Decrypt SSE-KMS encrypted state objects. Customer CMK ARNs are not known at
  # deploy time; scoped to the single read-only Decrypt action.
  statement {
    sid    = "S3RemoteStateKmsDecrypt"
    effect = "Allow"
    actions = [
      "kms:Decrypt",
    ]
    resources = ["*"]
  }
}

data "archive_file" "call_tf_cloud_api_zip" {
  type        = "zip"
  source_file = "${path.module}/../../app/call_tf_cloud_api_tool/handler.py"
  output_path = "${path.module}/artifacts/call_tf_cloud_api_tool.zip"
}

# --- call_cfn_api tool ---
# Read-only CloudFormation tool. Alternative to the Terraform state tool for
# customers who use CloudFormation as their IaC. Used to discover the AWS
# resources an application's stack(s) provision.

module "call_cfn_api_tool" {
  source           = "../modules/lambda"
  function_name    = "${var.project_name}-call-cfn-api"
  handler_name     = "handler.lambda_handler"
  description      = "Read-only CloudFormation tool for resource discovery (non-Terraform customers)"
  resource_policy  = data.aws_iam_policy_document.call_cfn_api_policy.json
  runtime          = "python3.13"
  code_archive     = data.archive_file.call_cfn_api_zip.output_path
  source_code_hash = data.archive_file.call_cfn_api_zip.output_base64sha256
  memory_size      = 256

  environment_variables = {
    REGION = "${data.aws_region.current.name}"
  }
}

data "aws_iam_policy_document" "call_cfn_api_policy" {
  #checkov:skip=CKV_AWS_356:All actions are read-only (Describe/List/Get) and the tool requires account-wide access to discover stacks across applications.
  statement {
    effect = "Allow"
    actions = [
      "cloudformation:Describe*",
      "cloudformation:List*",
      "cloudformation:Get*",
    ]
    resources = ["*"]
  }
}

data "archive_file" "call_cfn_api_zip" {
  type        = "zip"
  source_file = "${path.module}/../../app/call_cfn_api_tool/handler.py"
  output_path = "${path.module}/artifacts/call_cfn_api_tool.zip"
}

# --- call_aws_api_write tool ---

module "call_aws_api_write_tool" {
  source        = "../modules/lambda"
  function_name = "${var.project_name}-call-aws-api-write"
  handler_name  = "handler.lambda_handler"
  description   = "Write AWS API tool for DR infra operations (allowlisted)"
  resource_policy = data.aws_iam_policy_document.call_aws_api_write_policy.json
  runtime       = "python3.13"
  code_archive  = data.archive_file.call_aws_api_write_zip.output_path
  source_code_hash = data.archive_file.call_aws_api_write_zip.output_base64sha256
  memory_size   = 256
  timeout       = 60

  environment_variables = {
    REGION = "${data.aws_region.current.name}"
  }
}

data "aws_iam_policy_document" "call_aws_api_write_policy" {
  #checkov:skip=CKV_AWS_111:Write actions (StopInstances, StartBackupJob, etc.) target dynamic resources determined at DR execution time - cannot be scoped to specific ARNs.
  #checkov:skip=CKV_AWS_356:Target resource ARNs are determined dynamically during DR failover workflows and cannot be pre-defined.
  #checkov:skip=CKV_AWS_109:iam:UploadServerCertificate is required to provision DR certificates; target ARNs are dynamic.
  statement {
    effect = "Allow"
    actions = [
      "ec2:StopInstances",
      "ec2:StartInstances",
      "backup:StartBackupJob",
      "secretsmanager:ReplicateSecretToRegions",
      "acm:ImportCertificate",
      "iam:UploadServerCertificate",
      "kms:Decrypt",
    ]
    resources = ["*"]
  }
}

data "archive_file" "call_aws_api_write_zip" {
  type        = "zip"
  source_file = "${path.module}/../../app/call_aws_api_write_tool/handler.py"
  output_path = "${path.module}/artifacts/call_aws_api_write_tool.zip"
}

# --- request_approval tool ---

module "request_approval_tool" {
  source        = "../modules/lambda"
  function_name = "${var.project_name}-request-approval"
  handler_name  = "handler.lambda_handler"
  description   = "Human-in-the-loop approval gate via DynamoDB polling"
  resource_policy = data.aws_iam_policy_document.request_approval_policy.json
  runtime       = "python3.13"
  code_archive  = data.archive_file.request_approval_zip.output_path
  source_code_hash = data.archive_file.request_approval_zip.output_base64sha256
  memory_size   = 256
  timeout       = 900

  environment_variables = {
    REGION               = "${data.aws_region.current.name}"
    APPROVAL_TABLE_NAME  = module.dr_approvals.name
    POLL_INTERVAL_SECONDS = "5"
    APPROVAL_TIMEOUT_SECONDS = "600"
  }
}

data "aws_iam_policy_document" "request_approval_policy" {
  statement {
    effect = "Allow"
    actions = [
      "dynamodb:PutItem",
      "dynamodb:GetItem",
    ]
    resources = [
      module.dr_approvals.arn,
    ]
  }
}

data "archive_file" "request_approval_zip" {
  type        = "zip"
  source_file = "${path.module}/../../app/request_approval_tool/handler.py"
  output_path = "${path.module}/artifacts/request_approval_tool.zip"
}


# --- git_operation tool ---

resource "aws_secretsmanager_secret" "git_token" { # nosemgrep: terraform.aws.security.aws-secretsmanager-secret-unencrypted.aws-secretsmanager-secret-unencrypted
  #checkov:skip=CKV2_AWS_57:Rotation requires custom integration with GitLab token API.
  #checkov:skip=CKV_AWS_149:Encryption with a customer-managed CMK should be added for production.
  name        = "${var.project_name}-git-token"
  description = "Azure DevOps personal access token for Code Agent git operations"
}

resource "aws_secretsmanager_secret_version" "git_token" {
  secret_id     = aws_secretsmanager_secret.git_token.id
  secret_string = var.git_token
}

module "git_operation_tool" {
  source           = "../modules/lambda"
  function_name    = "${var.project_name}-git-operation"
  handler_name     = "handler.lambda_handler"
  description      = "Git operations tool for Code Agent (clone, branch, commit, PR, merge)"
  resource_policy  = data.aws_iam_policy_document.git_operation_policy.json
  runtime          = "python3.13"
  code_archive     = data.archive_file.git_operation_zip.output_path
  source_code_hash = data.archive_file.git_operation_zip.output_base64sha256
  memory_size      = 256
  timeout          = 60

  environment_variables = {
    REGION               = "${data.aws_region.current.name}"
    GIT_TOKEN_SECRET_ARN = aws_secretsmanager_secret.git_token.arn
    GIT_PROVIDER         = var.git_provider
    ADO_ORG              = var.ado_org
    ADO_PROJECT          = var.ado_project
    GITHUB_OWNER         = var.github_owner
    GITLAB_BASE_URL      = var.gitlab_base_url
  }
}

data "aws_iam_policy_document" "git_operation_policy" {
  statement {
    effect = "Allow"
    actions = [
      "secretsmanager:GetSecretValue",
    ]
    resources = [
      aws_secretsmanager_secret.git_token.arn,
    ]
  }
}

data "archive_file" "git_operation_zip" {
  type        = "zip"
  source_file = "${path.module}/../../app/git_operation_tool/handler.py"
  output_path = "${path.module}/artifacts/git_operation_tool.zip"
}
