# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

locals {
  coordinator_agent_name = "coordinator-agent"
}

# IAM Role
resource "aws_iam_role" "bedrock_coordinator_agent_runtime" {
  name = "${var.project_name}-${local.coordinator_agent_name}-runtime-role"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Principal = {
          Service = "bedrock-agentcore.amazonaws.com"
        }
        Action = "sts:AssumeRole"
      }
    ]
  })
}

resource "aws_iam_policy" "bedrock_coordinator_agent_runtime" {
  name        = "${local.coordinator_agent_name}-runtime-policy"
  description = "Permissions for Coordinator Agent Bedrock Runtime"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "Logging"
        Effect = "Allow"
        Action = [
          "logs:DescribeLogStreams",
          "logs:DescribeLogGroups",
          "logs:CreateLogGroup",
          "logs:CreateLogStream",
          "logs:PutLogEvents"
        ]
        Resource = [
          "arn:aws:logs:${data.aws_region.current.name}:${data.aws_caller_identity.current.account_id}:log-group:/aws/bedrock-agentcore/runtimes/*"
        ]
      },
      {
        Sid    = "AgentCore"
        Effect = "Allow"
        Action = [
          "bedrock-agentcore:*"
        ]
        Resource = ["*"]
      },
      {
        Sid    = "BedrockModelInvocation"
        Effect = "Allow"
        Action = [
          "bedrock:InvokeModel",
          "bedrock:InvokeModelWithResponseStream"
        ]
        Resource = [
          "arn:aws:bedrock:*::foundation-model/*",
          "arn:aws:bedrock:${data.aws_region.current.name}:${data.aws_caller_identity.current.account_id}:*"
        ]
      },
      {
        Sid    = "DynamoDBState"
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:UpdateItem",
          "dynamodb:Query",
          "dynamodb:BatchWriteItem"
        ]
        Resource = [
          module.dr_executions.arn,
          module.dr_tasks.arn,
          module.dr_approvals.arn,
          "${module.dr_executions.arn}/index/*",
          "${module.dr_tasks.arn}/index/*",
          "${module.dr_approvals.arn}/index/*"
        ]
      },
      {
        Sid    = "DynamoDBRegistry"
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem"
        ]
        Resource = [
          module.app_registry.arn
        ]
      },
      {
        Sid    = "S3Plans"
        Effect = "Allow"
        Action = [
          "s3:GetObject",
          "s3:PutObject",
          "s3:ListBucket"
        ]
        Resource = [
          module.plans_bucket.arn,
          "${module.plans_bucket.arn}/*"
        ]
      },
      {
        Sid    = "XRay"
        Effect = "Allow"
        Action = [
          "xray:PutTraceSegments",
          "xray:PutTelemetryRecords",
          "xray:GetSamplingRules",
          "xray:GetSamplingTargets"
        ]
        Resource = "*"
      }
    ]
  })
}

resource "aws_iam_role_policy_attachment" "bedrock_coordinator_agent_runtime_attach" {
  role       = aws_iam_role.bedrock_coordinator_agent_runtime.name
  policy_arn = aws_iam_policy.bedrock_coordinator_agent_runtime.arn
}

resource "aws_bedrockagentcore_agent_runtime" "coordinator_agent_runtime" {
  agent_runtime_name = "${replace(var.project_name, "-", "_")}_coordinator_agent_runtime"
  role_arn           = aws_iam_role.bedrock_coordinator_agent_runtime.arn

  agent_runtime_artifact {
    code_configuration {
      entry_point = ["app/coordination_agent/agent.py"]
      runtime     = "PYTHON_3_13"
      code {
        s3 {
          bucket = module.artifacts_bucket.name
          prefix = "coordination_agent.zip"
        }
      }
    }
  }

  environment_variables = {
    MCP_URL              = "${trimsuffix(aws_bedrockagentcore_gateway.agentcore_gateway.gateway_url, "/mcp")}/mcp"
    REGION               = data.aws_region.current.name
    AWS_REGION           = data.aws_region.current.name
    DDB_EXECUTIONS_TABLE = "${local.state_tables_prefix}-executions"
    DDB_TASKS_TABLE      = "${local.state_tables_prefix}-tasks"
    DDB_APPROVALS_TABLE  = "${local.state_tables_prefix}-approvals"
    DDB_REGISTRY_TABLE   = module.app_registry.name
    PLANS_BUCKET         = module.plans_bucket.name
    INFRA_WRITES_ENABLED = var.infra_writes_enabled
    DRY_RUN              = var.dry_run
    MODEL_ID             = "eu.anthropic.claude-sonnet-5"

    # Path-based invocation URLs for the sub-agent AgentCore Runtime gateway targets.
    READINESS_TARGET_URL = "${trimsuffix(aws_bedrockagentcore_gateway.agentcore_gateway.gateway_url, "/mcp")}/${var.project_name}-readiness-agent/invocations"
    INFRA_TARGET_URL     = "${trimsuffix(aws_bedrockagentcore_gateway.agentcore_gateway.gateway_url, "/mcp")}/${var.project_name}-infra-agent/invocations"
    CODE_TARGET_URL      = "${trimsuffix(aws_bedrockagentcore_gateway.agentcore_gateway.gateway_url, "/mcp")}/${var.project_name}-code-agent/invocations"
  }

  network_configuration {
    network_mode = "PUBLIC"
  }

  depends_on = [aws_s3_object.coordinator_agent]
}

resource "aws_s3_object" "coordinator_agent" {
  bucket = module.artifacts_bucket.name
  key    = "coordination_agent.zip"
  source = "${path.module}/artifacts/agents/coordination_agent.zip"
  etag   = filemd5("${path.module}/artifacts/agents/coordination_agent.zip")
}

# --- Outputs ---

output "coordinator_agent_runtime_arn" {
  description = "ARN of the deployed Coordinator Agent runtime"
  value       = aws_bedrockagentcore_agent_runtime.coordinator_agent_runtime.agent_runtime_arn
}
