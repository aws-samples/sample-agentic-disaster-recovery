# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

# Outputs that aren't already defined in per-resource .tf files.
# Existing outputs:
#   plans_bucket_name, plans_bucket_arn  — plans_bucket.tf
#   coordinator_agent_runtime_arn         — coordinator_agent.tf
#   dr_executions_table_name, dr_executions_arn
#   dr_tasks_table_name, dr_tasks_arn
#   dr_approvals_table_name, dr_approvals_arn, dr_approvals_stream_arn  — state.tf

output "artifacts_bucket_name" {
  description = "Name of the S3 bucket holding agent runtime zips"
  value       = module.artifacts_bucket.name
}

# -- Gateway outputs -------------------------------------------------------------------

output "gateway_id" {
  description = "Bedrock AgentCore Gateway ID"
  value       = aws_bedrockagentcore_gateway.agentcore_gateway.gateway_id
}

output "gateway_url" {
  description = "Bedrock AgentCore Gateway MCP URL"
  value       = aws_bedrockagentcore_gateway.agentcore_gateway.gateway_url
}

# -- Agent runtime ARNs ----------------------------------------------------------------

output "readiness_agent_runtime_arn" {
  description = "ARN of the Readiness Agent runtime"
  value       = aws_bedrockagentcore_agent_runtime.readiness_agent_runtime.agent_runtime_arn
}

output "infra_agent_runtime_arn" {
  description = "ARN of the Infra Agent runtime"
  value       = aws_bedrockagentcore_agent_runtime.infra_agent_runtime.agent_runtime_arn
}


