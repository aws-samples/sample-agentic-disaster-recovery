# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

locals {
  infra_agent_name = "infra-agent"
}

# IAM Role
resource "aws_iam_role" "bedrock_infra_agent_runtime" {
  name = "${var.project_name}-${local.infra_agent_name}-runtime-role"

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

# IAM Policy
resource "aws_iam_policy" "bedrock_infra_agent_runtime" {
  name        = "${local.infra_agent_name}-runtime-policy"
  description = "Permissions for Infra Agent Bedrock Runtime"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = [
          "logs:DescribeLogStreams",
          "logs:CreateLogGroup"
        ]
        Resource = [
          "arn:aws:logs:${data.aws_region.current.name}:${data.aws_caller_identity.current.account_id}:log-group:/aws/bedrock-agentcore/runtimes/*"
        ]
      },
      {
        Effect = "Allow"
        Action = [
          "logs:DescribeLogGroups"
        ]
        Resource = [
          "arn:aws:logs:${data.aws_region.current.name}:${data.aws_caller_identity.current.account_id}:log-group:*"
        ]
      },
      {
        Effect = "Allow"
        Action = [
          "logs:CreateLogStream",
          "logs:PutLogEvents"
        ]
        Resource = [
          "arn:aws:logs:${data.aws_region.current.name}:${data.aws_caller_identity.current.account_id}:log-group:/aws/bedrock-agentcore/runtimes/*:log-stream:*"
        ]
      },
      {
        Effect = "Allow"
        Action = [
          "xray:PutTraceSegments",
          "xray:PutTelemetryRecords",
          "xray:GetSamplingRules",
          "xray:GetSamplingTargets"
        ]
        Resource = "*"
      },
      {
        Effect   = "Allow"
        Action   = "cloudwatch:PutMetricData"
        Resource = "*"
        Condition = {
          StringEquals = {
            "cloudwatch:namespace" = "bedrock-agentcore"
          }
        }
      },
      {
        Sid    = "GetAgentAccessToken"
        Effect = "Allow"
        Action = [
          "bedrock-agentcore:GetWorkloadAccessToken",
          "bedrock-agentcore:GetWorkloadAccessTokenForJWT",
          "bedrock-agentcore:GetWorkloadAccessTokenForUserId"
        ]
        Resource = [
          "arn:aws:bedrock-agentcore:${data.aws_region.current.name}:${data.aws_caller_identity.current.account_id}:workload-identity-directory/default",
          "arn:aws:bedrock-agentcore:${data.aws_region.current.name}:${data.aws_caller_identity.current.account_id}:workload-identity-directory/default/workload-identity/agentName-*"
        ]
      },
      {
        Sid    = "BedrockAgentCoreInvoke"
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
      }
    ]
  })
}

# Attach policy to role
resource "aws_iam_role_policy_attachment" "bedrock_infra_agent_runtime_attach" {
  role       = aws_iam_role.bedrock_infra_agent_runtime.name
  policy_arn = aws_iam_policy.bedrock_infra_agent_runtime.arn
}

resource "aws_bedrockagentcore_agent_runtime" "infra_agent_runtime" {
  agent_runtime_name = "${replace(var.project_name, "-", "_")}_infra_agent_runtime"
  role_arn           = aws_iam_role.bedrock_infra_agent_runtime.arn

  agent_runtime_artifact {
    code_configuration {
      entry_point = ["infra_agent.py"]
      runtime     = "PYTHON_3_13"
      code {
        s3 {
          bucket = module.artifacts_bucket.name
          prefix = "infra_agent.zip"
        }
      }
    }
  }

  environment_variables = {
    MCP_URL = "${trimsuffix(aws_bedrockagentcore_gateway.agentcore_gateway.gateway_url, "/mcp")}/mcp"
    REGION  = "${data.aws_region.current.name}"
  }
  network_configuration {
    network_mode = "PUBLIC"
  }
  depends_on = [aws_s3_object.infra_agent]
}

# --- Gateway target for infra_agent sub-agent ---

resource "aws_bedrockagentcore_gateway_target" "infra_agent" {
  name               = "${var.project_name}-infra-agent"
  gateway_identifier = aws_bedrockagentcore_gateway.agentcore_gateway.gateway_id
  description        = "Delegate infrastructure write operations directly to the Infra Agent runtime (AgentCore Runtime target)"

  credential_provider_configuration {
    gateway_iam_role {}
  }

  target_configuration {
    http {
      agentcore_runtime {
        arn       = aws_bedrockagentcore_agent_runtime.infra_agent_runtime.agent_runtime_arn
        qualifier = "DEFAULT"
      }
    }
  }
  depends_on = [aws_iam_role_policy_attachment.bedrock_gateway_attach]
}
