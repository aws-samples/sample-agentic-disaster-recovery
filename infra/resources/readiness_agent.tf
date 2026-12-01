# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

locals {
  agent_name = "readiness-agent"
}

# IAM Role
resource "aws_iam_role" "bedrock_readiness_agent_runtime" {
  name = "${var.project_name}-${local.agent_name}-runtime-role"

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

resource "aws_iam_policy" "bedrock_readiness_agent_runtime" {
  name        = "${local.agent_name}-runtime-policy"
  description = "Permissions for Bedrock Agent Runtime"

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
resource "aws_iam_role_policy_attachment" "bedrock_readiness_agent_runtime_attach" {
  role       = aws_iam_role.bedrock_readiness_agent_runtime.name
  policy_arn = aws_iam_policy.bedrock_readiness_agent_runtime.arn
}


resource "aws_bedrockagentcore_agent_runtime" "readiness_agent_runtime" {
  agent_runtime_name = "${replace(var.project_name, "-", "_")}_readiness_agent_runtime"
  role_arn           = aws_iam_role.bedrock_readiness_agent_runtime.arn

  agent_runtime_artifact {
    code_configuration {
      entry_point = ["readiness_agent.py"]
      runtime     = "PYTHON_3_13"
      code {
        s3 {
          bucket = module.artifacts_bucket.name
          prefix = "readiness_agent.zip"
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
  depends_on = [aws_s3_object.readiness_agent]
}