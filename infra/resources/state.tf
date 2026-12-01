# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

# DynamoDB state tables for the coordinator.
#
# Three tables total:
#   - dr_executions (S04/T1)
#   - dr_tasks (S04/T1)
#   - dr_approvals with Streams (S04/T2)
#
# All use on-demand billing, PITR, and KMS encryption (inherited from the
# ``infra/modules/dynamodb`` module). Only ``dr_approvals`` has streams
# enabled — those are the signal the external approval service listens to.

locals {
  state_tables_prefix = "${var.project_name}-dr"
}

# -- dr_executions ---------------------------------------------------------------------

module "dr_executions" {
  source     = "../modules/dynamodb"
  table_name = "${local.state_tables_prefix}-executions"
  hash_key   = "execution_id"

  # Additional attributes needed by the status-startedAt GSI.
  attributes = [
    { name = "status", type = "S" },
    { name = "started_at", type = "S" },
  ]

  global_secondary_indices = [
    {
      name      = "status-startedAt-index"
      hash_key  = "status"
      range_key = "started_at"
    },
  ]

  # Streams NOT enabled — design §5.1.1.
  stream_enabled = false
}

# -- dr_tasks --------------------------------------------------------------------------

module "dr_tasks" {
  source     = "../modules/dynamodb"
  table_name = "${local.state_tables_prefix}-tasks"
  hash_key   = "execution_id"
  range_key  = "task_key"

  # Additional attributes for the GSI on status.
  attributes = [
    { name = "status", type = "S" },
  ]

  global_secondary_indices = [
    {
      name      = "executionId-status-index"
      hash_key  = "execution_id"
      range_key = "status"
    },
  ]

  stream_enabled = false
}

# -- dr_approvals (with Streams) -------------------------------------------------------

module "dr_approvals" {
  source     = "../modules/dynamodb"
  table_name = "${local.state_tables_prefix}-approvals"
  hash_key   = "approval_id"

  # GSI requires execution_id + status attributes declared.
  attributes = [
    { name = "execution_id", type = "S" },
    { name = "status", type = "S" },
  ]

  global_secondary_indices = [
    {
      # Matches ``APPROVALS_GSI_NAME`` in app/coordination_agent/state.py.
      name      = "executionId-status-index"
      hash_key  = "execution_id"
      range_key = "status"
    },
  ]

  # Design §5.1.3: NEW_AND_OLD_IMAGES stream for the approval service.
  stream_enabled = true
}

# -- Outputs ---------------------------------------------------------------------------

output "dr_executions_table_name" {
  value       = "${local.state_tables_prefix}-executions"
  description = "Name of the dr_executions DynamoDB table."
}

output "dr_executions_arn" {
  value       = module.dr_executions.arn
  description = "ARN of the dr_executions DynamoDB table."
}

output "dr_tasks_table_name" {
  value       = "${local.state_tables_prefix}-tasks"
  description = "Name of the dr_tasks DynamoDB table."
}

output "dr_tasks_arn" {
  value       = module.dr_tasks.arn
  description = "ARN of the dr_tasks DynamoDB table."
}

output "dr_approvals_table_name" {
  value       = "${local.state_tables_prefix}-approvals"
  description = "Name of the dr_approvals DynamoDB table."
}

output "dr_approvals_arn" {
  value       = module.dr_approvals.arn
  description = "ARN of the dr_approvals DynamoDB table."
}

output "dr_approvals_stream_arn" {
  value       = module.dr_approvals.stream_arn
  description = "ARN of the dr_approvals DynamoDB Streams endpoint."
}
