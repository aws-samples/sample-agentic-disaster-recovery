# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

# IAM Role for Bedrock AgentCore Gateway
resource "aws_iam_role" "agentcore_gateway" {
  name = "${var.project_name}-gateway-role"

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

# IAM Policy for Bedrock AgentCore Gateway
resource "aws_iam_policy" "bedrock_gateway_policy" {
  name        = "${var.project_name}-gateway-policy"
  description = "Permissions for Bedrock AgentCore Gateway"

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "BaseGateway"
        Effect   = "Allow",
        Action   = ["bedrock-agentcore:GetGateway"],
        Resource = ["arn:aws:bedrock-agentcore:${data.aws_region.current.name}:${data.aws_caller_identity.current.account_id}:gateway/*"]
      },
      {
        Sid    = "GatewayLambdaTarget"
        Effect = "Allow",
        Action = ["lambda:InvokeFunction"],
        Resource = [
          module.call_aws_api_tool.arn,
          module.call_tf_cloud_api_tool.arn,
          module.call_cfn_api_tool.arn,
          module.call_aws_api_write_tool.arn,
          module.request_approval_tool.arn,
          module.git_operation_tool.arn
        ]
      },
      {
        # AgentCore Runtime gateway targets: the gateway invokes each sub-agent
        # runtime directly (replacing the former agent-proxy Lambda).
        Sid    = "GatewayAgentCoreRuntimeTarget"
        Effect = "Allow",
        Action = ["bedrock-agentcore:InvokeAgentRuntime"],
        Resource = [
          aws_bedrockagentcore_agent_runtime.readiness_agent_runtime.agent_runtime_arn,
          "${aws_bedrockagentcore_agent_runtime.readiness_agent_runtime.agent_runtime_arn}/*",
          aws_bedrockagentcore_agent_runtime.infra_agent_runtime.agent_runtime_arn,
          "${aws_bedrockagentcore_agent_runtime.infra_agent_runtime.agent_runtime_arn}/*",
          aws_bedrockagentcore_agent_runtime.code_agent_runtime.agent_runtime_arn,
          "${aws_bedrockagentcore_agent_runtime.code_agent_runtime.agent_runtime_arn}/*"
        ]
      }
    ]
  })
}

# Attach policy to mock agent role
resource "aws_iam_role_policy_attachment" "bedrock_gateway_attach" {
  role       = aws_iam_role.agentcore_gateway.name
  policy_arn = aws_iam_policy.bedrock_gateway_policy.arn
}

resource "aws_bedrockagentcore_gateway" "agentcore_gateway" {
  name            = "${var.project_name}-agent-gateway"
  description     = "AgentCore Gateway to use MCP tools"
  authorizer_type = "AWS_IAM"
  role_arn        = aws_iam_role.agentcore_gateway.arn

  # NOTE: protocol_type is intentionally omitted. Setting protocol_type = "MCP"
  # at creation makes the gateway reject http.agentcore_runtime targets with
  # "HTTP target configuration is not supported for gateways with MCP protocol
  # type" (observed in eu-west-1). A gateway created without protocol_type
  # reports protocolType=null and accepts BOTH Lambda MCP tool targets AND HTTP
  # AgentCore Runtime targets. Do not re-add protocol_type.
}

resource "aws_bedrockagentcore_gateway_target" "call_aws_api" {
  name               = "${var.project_name}-call-aws-api"
  gateway_identifier = aws_bedrockagentcore_gateway.agentcore_gateway.gateway_id
  description        = "Read-only AWS API tool for DR readiness checks"

  credential_provider_configuration {
    gateway_iam_role {}
  }

  target_configuration {
    mcp {
      lambda {
        lambda_arn = module.call_aws_api_tool.arn

        tool_schema {
          inline_payload {
            name        = "call_aws_api"
            description = "Call a read-only AWS API operation via boto3. Only Describe*, List*, Get* operations are allowed."

            input_schema {
              type = "object"

              property {
                name        = "service"
                type        = "string"
                description = "AWS service name (e.g. ec2, rds, secretsmanager)"
                required    = true
              }

              property {
                name        = "operation"
                type        = "string"
                description = "API operation in PascalCase (e.g. DescribeDBSnapshots, ListSecrets)"
                required    = true
              }

              property {
                name        = "parameters"
                type        = "object"
                description = "Optional parameters to pass to the API call"
                required    = false
              }

              property {
                name        = "region"
                type        = "string"
                description = "AWS region to target (e.g. eu-west-1)"
                required    = false
              }
            }
          }
        }
      }
    }
  }
  depends_on = [aws_iam_role_policy_attachment.bedrock_gateway_attach]
}

resource "aws_bedrockagentcore_gateway_target" "call_tf_cloud_api" {
  name               = "${var.project_name}-call-tf-cloud-api"
  gateway_identifier = aws_bedrockagentcore_gateway.agentcore_gateway.gateway_id
  description        = "Read-only Terraform state tool (Terraform Cloud or S3 backend) for workspace state discovery"

  credential_provider_configuration {
    gateway_iam_role {}
  }

  target_configuration {
    mcp {
      lambda {
        lambda_arn = module.call_tf_cloud_api_tool.arn

        tool_schema {
          inline_payload {
            name        = "call_tf_cloud_api"
            description = "Read Terraform state to discover which AWS resources an application uses. Supports two backends via 'source': 'tfc' (Terraform Cloud, default - full run/plan support) or 's3' (Terraform S3 remote-state backend - get_state only)."

            input_schema {
              type = "object"

              property {
                name        = "source"
                type        = "string"
                description = "State backend: 'tfc' (Terraform Cloud, default) or 's3' (S3 remote-state backend)"
                required    = false
              }

              property {
                name        = "operation"
                type        = "string"
                description = "For tfc: get_state, get_workspace, list_runs, get_run, get_plan. For s3: get_state only"
                required    = true
              }

              property {
                name        = "organization"
                type        = "string"
                description = "TF Cloud organization name (required when source=tfc)"
                required    = false
              }

              property {
                name        = "workspace"
                type        = "string"
                description = "TF Cloud workspace name (required when source=tfc)"
                required    = false
              }

              property {
                name        = "params"
                type        = "object"
                description = "Additional parameters. tfc: run_id for get_run/get_plan. s3: bucket (required), key (required, path to the .tfstate object), region (optional)"
                required    = false
              }
            }
          }
        }
      }
    }
  }
  depends_on = [aws_iam_role_policy_attachment.bedrock_gateway_attach]
}

resource "aws_bedrockagentcore_gateway_target" "call_cfn_api" {
  name               = "${var.project_name}-call-cfn-api"
  gateway_identifier = aws_bedrockagentcore_gateway.agentcore_gateway.gateway_id
  description        = "Read-only CloudFormation tool for resource discovery (alternative to Terraform for non-Terraform customers)"

  credential_provider_configuration {
    gateway_iam_role {}
  }

  target_configuration {
    mcp {
      lambda {
        lambda_arn = module.call_cfn_api_tool.arn

        tool_schema {
          inline_payload {
            name        = "call_cfn_api"
            description = "Call a read-only CloudFormation API operation via boto3 to discover the AWS resources an application's stack(s) provision. Only Describe*, List*, Get* operations are allowed (e.g. DescribeStacks, ListStackResources, GetTemplate). Use this instead of call_tf_cloud_api for customers who use CloudFormation rather than Terraform."

            input_schema {
              type = "object"

              property {
                name        = "operation"
                type        = "string"
                description = "CloudFormation operation in PascalCase (e.g. DescribeStacks, ListStackResources, DescribeStackResources, GetTemplate, ListStacks)"
                required    = true
              }

              property {
                name        = "parameters"
                type        = "object"
                description = "Optional parameters to pass to the API call (e.g. {\"StackName\": \"payments-app-prod\"})"
                required    = false
              }

              property {
                name        = "region"
                type        = "string"
                description = "AWS region to target (e.g. eu-west-1)"
                required    = false
              }
            }
          }
        }
      }
    }
  }
  depends_on = [aws_iam_role_policy_attachment.bedrock_gateway_attach]
}

resource "aws_bedrockagentcore_gateway_target" "call_aws_api_write" {
  name               = "${var.project_name}-call-aws-api-write"
  gateway_identifier = aws_bedrockagentcore_gateway.agentcore_gateway.gateway_id
  description        = "Write AWS API tool for DR infrastructure operations (allowlisted)"

  credential_provider_configuration {
    gateway_iam_role {}
  }

  target_configuration {
    mcp {
      lambda {
        lambda_arn = module.call_aws_api_write_tool.arn

        tool_schema {
          inline_payload {
            name        = "call_aws_api_write"
            description = "Execute a write AWS API operation. ONLY allowed operations: ec2:StopInstances, ec2:StartInstances, backup:StartBackupJob, secretsmanager:ReplicateSecretToRegions, acm:ImportCertificate, iam:UploadServerCertificate."

            input_schema {
              type = "object"

              property {
                name        = "service"
                type        = "string"
                description = "AWS service name (e.g. ec2, backup, secretsmanager, acm, iam)"
                required    = true
              }

              property {
                name        = "operation"
                type        = "string"
                description = "API operation in PascalCase (e.g. StopInstances, StartBackupJob)"
                required    = true
              }

              property {
                name        = "parameters"
                type        = "object"
                description = "Parameters to pass to the API call"
                required    = true
              }

              property {
                name        = "region"
                type        = "string"
                description = "AWS region to target (e.g. eu-west-1)"
                required    = false
              }
            }
          }
        }
      }
    }
  }
  depends_on = [aws_iam_role_policy_attachment.bedrock_gateway_attach]
}

# --- Sub-agent gateway targets (coordinator dispatches to these via MCP) ---

resource "aws_bedrockagentcore_gateway_target" "readiness_agent" {
  name               = "${var.project_name}-readiness-agent"
  gateway_identifier = aws_bedrockagentcore_gateway.agentcore_gateway.gateway_id
  description        = "Delegate readiness checks directly to the Readiness Agent runtime (AgentCore Runtime target)"

  credential_provider_configuration {
    gateway_iam_role {}
  }

  target_configuration {
    http {
      agentcore_runtime {
        arn       = aws_bedrockagentcore_agent_runtime.readiness_agent_runtime.agent_runtime_arn
        qualifier = "DEFAULT"
      }
    }
  }
  depends_on = [aws_iam_role_policy_attachment.bedrock_gateway_attach]
}

resource "aws_bedrockagentcore_gateway_target" "request_approval" {
  name               = "${var.project_name}-request-approval"
  gateway_identifier = aws_bedrockagentcore_gateway.agentcore_gateway.gateway_id
  description        = "Human-in-the-loop approval gate for destructive operations"

  credential_provider_configuration {
    gateway_iam_role {}
  }

  target_configuration {
    mcp {
      lambda {
        lambda_arn = module.request_approval_tool.arn

        tool_schema {
          inline_payload {
            name        = "request_approval"
            description = "Request human approval before executing a destructive operation. Blocks until approved or rejected."

            input_schema {
              type = "object"

              property {
                name        = "action_description"
                type        = "string"
                description = "Human-readable description of the action requiring approval"
                required    = true
              }

              property {
                name        = "action_type"
                type        = "string"
                description = "Category of action (e.g. stop_instances, start_instances, start_backup)"
                required    = true
              }

              property {
                name        = "resource_details"
                type        = "object"
                description = "Details about the resources affected (instance IDs, ARNs, regions, etc.)"
                required    = false
              }

              property {
                name        = "workflow_id"
                type        = "string"
                description = "ID of the current DR workflow for correlation"
                required    = false
              }
            }
          }
        }
      }
    }
  }
  depends_on = [aws_iam_role_policy_attachment.bedrock_gateway_attach]
}

resource "aws_bedrockagentcore_gateway_target" "git_operation" {
  name               = "${var.project_name}-git-operation"
  gateway_identifier = aws_bedrockagentcore_gateway.agentcore_gateway.gateway_id
  description        = "Git operations tool for Code Agent (clone, branch, commit, PR, merge)"

  credential_provider_configuration {
    gateway_iam_role {}
  }

  target_configuration {
    mcp {
      lambda {
        lambda_arn = module.git_operation_tool.arn

        tool_schema {
          inline_payload {
            name        = "git_operation"
            description = "Perform git operations against a Terraform repo. Operations: clone (verify access), branch (create branch), commit (add files), push (no-op for API), create_pr (create merge request), merge_pr (merge), list_files (list directory contents), get_file (read file content)."

            input_schema {
              type = "object"

              property {
                name        = "operation"
                type        = "string"
                description = "One of: clone, branch, commit, push, create_pr, merge_pr, list_files, get_file"
                required    = true
              }

              property {
                name        = "repo_url"
                type        = "string"
                description = "Git repository URL (e.g. https://gitlab.com/org/project)"
                required    = true
              }

              property {
                name        = "branch_name"
                type        = "string"
                description = "Branch name (for branch, commit, push, create_pr)"
                required    = false
              }

              property {
                name        = "source_branch"
                type        = "string"
                description = "Source branch to create from (default: main)"
                required    = false
              }

              property {
                name        = "files"
                type        = "object"
                description = "Map of file_path to file content (for commit operation)"
                required    = false
              }

              property {
                name        = "commit_message"
                type        = "string"
                description = "Commit message (for commit operation)"
                required    = false
              }

              property {
                name        = "pr_title"
                type        = "string"
                description = "Merge request title (for create_pr)"
                required    = false
              }

              property {
                name        = "pr_description"
                type        = "string"
                description = "Merge request description (for create_pr)"
                required    = false
              }

              property {
                name        = "pr_id"
                type        = "string"
                description = "Merge request IID (for merge_pr)"
                required    = false
              }

              property {
                name        = "target_branch"
                type        = "string"
                description = "Target branch for merge request (default: main)"
                required    = false
              }

              property {
                name        = "path"
                type        = "string"
                description = "File or directory path (for list_files, get_file)"
                required    = false
              }

              property {
                name        = "ref"
                type        = "string"
                description = "Branch or commit ref to read from (for list_files, get_file; default: main)"
                required    = false
              }
            }
          }
        }
      }
    }
  }
  depends_on = [aws_iam_role_policy_attachment.bedrock_gateway_attach]
}
