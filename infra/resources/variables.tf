# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

variable "target_region" {
  type        = string
  description = "Target AWS region for deployment"
}

variable "project_name" {
  type        = string
  description = "Name of the project to be attached as tag to all resources"
}

variable "tfc_token" {
  type        = string
  description = "Terraform Cloud API token for read-only workspace access"
  sensitive   = true
  default     = "placeholder-not-configured"
}

variable "gitlab_base_url" {
  description = "GitLab instance base URL for Code Agent git operations"
  type        = string
  default     = "https://gitlab.com"
}

variable "gitlab_token" {
  description = "GitLab API token for Code Agent"
  type        = string
  sensitive   = true
  default     = "placeholder"
}

variable "agent_vpc_id" {
  description = "VPC ID for validation tool Lambdas (empty = no VPC attachment)"
  type        = string
  default     = ""
}

variable "agent_subnet_ids" {
  description = "Subnet IDs for VPC-attached validation Lambdas"
  type        = list(string)
  default     = []
}

variable "infra_writes_enabled" {
  description = "Enable infra agent write operations (false = manual approval mode)"
  type        = string
  default     = "false"
}

variable "dry_run" {
  description = "Enable dry-run mode (no sub-agent calls, tasks marked skipped)"
  type        = string
  default     = "false"
}

variable "git_token" {
  type        = string
  description = "Git personal access token for Code Agent (works with GitHub, ADO, or GitLab)"
  sensitive   = true
}

variable "git_provider" {
  type        = string
  description = "Git provider: github, ado, or gitlab"
  default     = "github"
}

variable "ado_org" {
  type        = string
  description = "Azure DevOps organization name (required if git_provider=ado)"
  default     = ""
}

variable "ado_project" {
  type        = string
  description = "Azure DevOps project name (required if git_provider=ado)"
  default     = ""
}

variable "github_owner" {
  type        = string
  description = "GitHub owner/org (required if git_provider=github)"
  default     = ""
}

# -- DR Control Panel (F06 UI) ---------------------------------------------------------
# All control-panel resources are gated behind `cp_enabled`. When false (default),
# no ECS/ALB/ECR resources are created and the agent platform deploys on its own.

variable "cp_enabled" {
  description = "Deploy the DR Control Panel UI (ECS Fargate + ALB + ECR). Requires cp_vpc_id, subnets and cp_certificate_arn."
  type        = bool
  default     = false
}

variable "cp_vpc_id" {
  description = "VPC ID for the DR Control Panel ECS deployment. Ignored when cp_create_network = true (a VPC is created instead)."
  type        = string
  default     = ""
}

variable "cp_create_network" {
  description = "Test/demo convenience: create a minimal 2-AZ VPC (public+private subnets, IGW, NAT) for the control panel instead of supplying cp_vpc_id/subnets. Leave false for production — bring your own governed VPC. Only effective when cp_enabled = true."
  type        = bool
  default     = false
}

variable "cp_vpc_cidr" {
  description = "VPC CIDR block for control panel security group rules"
  type        = string
  default     = "10.0.0.0/16"
}

variable "cp_public_subnet_ids" {
  description = "Public subnets for the control panel ALB"
  type        = list(string)
  default     = []
}

variable "cp_private_subnet_ids" {
  description = "Private subnets for the control panel ECS tasks"
  type        = list(string)
  default     = []
}

variable "cp_allowed_cidrs" {
  description = "CIDR blocks allowed to reach the control panel ALB. REQUIRED when cp_enabled = true (enforced by a precondition on the ALB) — there is deliberately no permissive default. The UI triggers destructive DR operations, so restrict to your operator network/VPN rather than 0.0.0.0/0 (Cognito auth still applies on top). Unused when cp_enabled = false."
  type        = list(string)
  default     = []
}

variable "cp_certificate_arn" {
  description = "ACM certificate ARN for HTTPS on the control panel ALB"
  type        = string
  default     = ""
}

variable "cp_listener_protocol" {
  description = "ALB listener protocol: HTTPS (requires cp_certificate_arn) or HTTP (test only — plaintext, no cert)"
  type        = string
  default     = "HTTPS"
  validation {
    condition     = contains(["HTTP", "HTTPS"], var.cp_listener_protocol)
    error_message = "cp_listener_protocol must be HTTP or HTTPS."
  }
}

variable "cp_assign_public_ip" {
  description = "Assign public IPs to ECS tasks so they can reach ECR/DynamoDB/AgentCore in a public subnet without a NAT gateway"
  type        = bool
  default     = false
}

variable "cp_container_image" {
  description = "Docker image URI for the control panel (set by the deploy script after build/push)"
  type        = string
  default     = "PLACEHOLDER:latest"
}

variable "cp_desired_count" {
  description = "Number of Fargate tasks for the control panel. Safe to scale beyond 1: authentication is handled by the ALB + Cognito and identity is carried in a signed per-request header, so the app holds no in-process session state."
  type        = number
  default     = 1
}

variable "cp_enable_deletion_protection" {
  description = "Enable ALB deletion protection (set true for production; false eases teardown of demo stacks)"
  type        = bool
  default     = false
}

variable "cp_access_logs_enabled" {
  description = "Enable ALB access logging to the plans bucket. Requires the bucket policy to permit ELB log delivery."
  type        = bool
  default     = false
}

variable "cp_cognito_domain_prefix" {
  description = "Globally-unique prefix for the Cognito hosted-UI domain (https://<prefix>.auth.<region>.amazoncognito.com). Defaults to \"<project_name>-dr-cp\" when left empty. Only used when the control panel is deployed with the HTTPS listener."
  type        = string
  default     = ""
}

variable "cp_base_url" {
  description = "Public base URL users hit (e.g. https://dr.example.com) for Cognito OAuth callback/logout URLs. Leave empty to use the ALB DNS name — set this when you front the ALB with a custom domain whose certificate you supplied via cp_certificate_arn."
  type        = string
  default     = ""
}
