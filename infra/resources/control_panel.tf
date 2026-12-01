# DR Control Panel — ECS Fargate deployment
#
# Deploys the control panel web UI as a containerized service behind an ALB.
# Reads from the coordinator's DynamoDB tables and invokes the coordinator
# runtime to trigger workflows.
#
# Reused from the original engagement repo (zurich-agentic-dr @ UI-dev,
# infra/resources/control_panel.tf). Adapted for the reusable asset:
#   - gated behind `var.cp_enabled` (count) so agent-only deploys still apply
#     cleanly without a VPC / subnets / ACM certificate
#   - a private ECR repository is created here so the deploy script has a
#     push target (the original relied on an externally-supplied image URI)
#   - ALB access logs and deletion protection are toggleable to keep the
#     single-command apply working out of the box

locals {
  cp_service_name   = "dr-control-panel"
  cp_log_group_name = "ecs/dr-control-panel"
  cp_container_port = 8000
  cp_alb_port       = var.cp_listener_protocol == "HTTPS" ? 443 : 80
}

# ECR repository — push target for the control panel image
resource "aws_ecr_repository" "control_panel" {
  count = var.cp_enabled ? 1 : 0

  name                 = "${var.project_name}-${local.cp_service_name}"
  image_tag_mutability = "MUTABLE"
  force_delete         = true

  image_scanning_configuration {
    scan_on_push = true
  }

  encryption_configuration {
    encryption_type = "KMS"
  }
}

resource "aws_ecr_lifecycle_policy" "control_panel" {
  count = var.cp_enabled ? 1 : 0

  repository = aws_ecr_repository.control_panel[0].name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Keep only the 10 most recent images"
      selection = {
        tagStatus   = "any"
        countType   = "imageCountMoreThan"
        countNumber = 10
      }
      action = { type = "expire" }
    }]
  })
}

# ECS Cluster
resource "aws_ecs_cluster" "control_panel" {
  count = var.cp_enabled ? 1 : 0

  name = "${var.project_name}-${local.cp_service_name}-cluster"

  setting {
    name  = "containerInsights"
    value = "enabled"
  }
}

resource "aws_ecs_cluster_capacity_providers" "control_panel" {
  count = var.cp_enabled ? 1 : 0

  cluster_name = aws_ecs_cluster.control_panel[0].name

  capacity_providers = ["FARGATE"]

  default_capacity_provider_strategy {
    base              = 1
    weight            = 100
    capacity_provider = "FARGATE"
  }
}

# IAM Roles
resource "aws_iam_role" "cp_task_execution_role" {
  count = var.cp_enabled ? 1 : 0

  name = "${var.project_name}-${local.cp_service_name}-exec-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy_attachment" "cp_task_execution_policy" {
  count = var.cp_enabled ? 1 : 0

  role       = aws_iam_role.cp_task_execution_role[0].name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

resource "aws_iam_role" "cp_task_role" {
  count = var.cp_enabled ? 1 : 0

  name = "${var.project_name}-${local.cp_service_name}-task-role"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

# DynamoDB access — scoped to the four tables
resource "aws_iam_role_policy" "cp_dynamodb" {
  count = var.cp_enabled ? 1 : 0

  name = "${local.cp_service_name}-dynamodb"
  role = aws_iam_role.cp_task_role[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = [
        "dynamodb:GetItem",
        "dynamodb:PutItem",
        "dynamodb:UpdateItem",
        "dynamodb:Query",
        "dynamodb:Scan",
      ]
      Resource = [
        module.dr_executions.arn,
        "${module.dr_executions.arn}/index/*",
        module.dr_tasks.arn,
        "${module.dr_tasks.arn}/index/*",
        module.dr_approvals.arn,
        "${module.dr_approvals.arn}/index/*",
        "arn:aws:dynamodb:${var.target_region}:${data.aws_caller_identity.current.account_id}:table/dr-application-registry",
      ]
    }]
  })
}

# Bedrock AgentCore invoke — scoped to coordinator runtime
resource "aws_iam_role_policy" "cp_bedrock" {
  count = var.cp_enabled ? 1 : 0

  name = "${local.cp_service_name}-bedrock"
  role = aws_iam_role.cp_task_role[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = ["bedrock-agentcore:InvokeAgentRuntime"]
      # InvokeAgentRuntime authorizes against the runtime AND its runtime-endpoint
      # sub-resource (arn:.../runtime/<name>/runtime-endpoint/DEFAULT). Granting only
      # the runtime ARN yields AccessDenied on the endpoint, so include the child ARNs.
      Resource = [
        aws_bedrockagentcore_agent_runtime.coordinator_agent_runtime.agent_runtime_arn,
        "${aws_bedrockagentcore_agent_runtime.coordinator_agent_runtime.agent_runtime_arn}/*",
      ]
    }]
  })
}

# CloudWatch Logs
resource "aws_iam_role_policy" "cp_cloudwatch" {
  count = var.cp_enabled ? 1 : 0

  name = "${local.cp_service_name}-cloudwatch"
  role = aws_iam_role.cp_task_role[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
      Resource = "arn:aws:logs:${var.target_region}:*:log-group:${local.cp_log_group_name}:*"
    }]
  })
}


# CloudWatch Log Group
module "cp_logs" {
  count = var.cp_enabled ? 1 : 0

  source   = "../modules/cloudwatch_log_group"
  name     = local.cp_log_group_name
  roles    = [aws_iam_role.cp_task_execution_role[0].arn]
  services = ["logs.${var.target_region}.amazonaws.com"]
}

# ALB
resource "aws_security_group" "cp_alb" {
  count = var.cp_enabled ? 1 : 0

  name_prefix = "${local.cp_service_name}-alb-"
  description = "ALB security group for DR Control Panel"
  vpc_id      = local.cp_vpc_id

  ingress {
    description = "Inbound from allowed CIDRs"
    from_port   = local.cp_alb_port
    to_port     = local.cp_alb_port
    protocol    = "tcp"
    cidr_blocks = var.cp_allowed_cidrs
  }

  egress {
    description = "Allow traffic to ECS tasks"
    from_port   = local.cp_container_port
    to_port     = local.cp_container_port
    protocol    = "tcp"
    cidr_blocks = [local.cp_vpc_cidr]
  }

  # The authenticate-cognito action makes the ALB itself call the Cognito OIDC
  # token/userinfo endpoints over HTTPS, so the ALB needs egress to the internet
  # on 443. Without this, login hangs at the token exchange.
  egress {
    description = "HTTPS to Cognito OIDC endpoints"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_lb" "control_panel" {
  count = var.cp_enabled ? 1 : 0

  #checkov:skip=CKV2_AWS_28:WAF protection is a path-to-production item; ALB is restricted to allowed CIDRs via security group.
  name               = "${var.project_name}-${local.cp_service_name}"
  internal           = false
  load_balancer_type = "application"
  security_groups    = [aws_security_group.cp_alb[0].id]
  subnets            = local.cp_public_subnet_ids

  enable_deletion_protection = var.cp_enable_deletion_protection
  drop_invalid_header_fields = true
  # Explicit (not "monitor") — satisfies Palisade ELBv2 HTTP desync control.
  desync_mitigation_mode = "defensive"

  lifecycle {
    precondition {
      condition     = length(var.cp_allowed_cidrs) > 0
      error_message = "cp_allowed_cidrs must be set when cp_enabled = true (e.g. [\"203.0.113.0/24\"]). Restrict to your operator network/VPN; it has no permissive default."
    }
  }

  dynamic "access_logs" {
    for_each = var.cp_access_logs_enabled ? [1] : []
    content {
      bucket  = module.plans_bucket.name
      prefix  = "alb-logs/${local.cp_service_name}"
      enabled = true
    }
  }
}

resource "aws_lb_target_group" "control_panel" {
  count = var.cp_enabled ? 1 : 0

  name        = "${var.project_name}-cp"
  port        = local.cp_container_port
  protocol    = "HTTP"
  vpc_id      = local.cp_vpc_id
  target_type = "ip"

  health_check {
    enabled             = true
    path                = "/health"
    port                = "traffic-port"
    protocol            = "HTTP"
    healthy_threshold   = 2
    unhealthy_threshold = 3
    timeout             = 5
    interval            = 30
    matcher             = "200"
  }
}

resource "aws_lb_listener" "cp_https" {
  count = var.cp_enabled ? 1 : 0

  load_balancer_arn = aws_lb.control_panel[0].arn
  port              = local.cp_alb_port
  protocol          = var.cp_listener_protocol
  ssl_policy        = var.cp_listener_protocol == "HTTPS" ? "ELBSecurityPolicy-TLS13-1-2-2021-06" : null
  certificate_arn   = var.cp_listener_protocol == "HTTPS" ? var.cp_certificate_arn : null

  # When HTTPS, authenticate at the ALB against Cognito before forwarding.
  # on_unauthenticated_request=authenticate => the ALB redirects anonymous
  # callers to the Cognito hosted UI, so unauthenticated traffic never reaches
  # the task. HTTP (test) mode has no ALB auth; the app gates itself fail-closed.
  dynamic "default_action" {
    for_each = var.cp_listener_protocol == "HTTPS" ? [1] : []
    content {
      type  = "authenticate-cognito"
      order = 1
      authenticate_cognito {
        user_pool_arn              = aws_cognito_user_pool.cp[0].arn
        user_pool_client_id        = aws_cognito_user_pool_client.cp[0].id
        user_pool_domain           = aws_cognito_user_pool_domain.cp[0].domain
        on_unauthenticated_request = "authenticate"
        scope                      = "openid email profile"
        session_timeout            = 28800
      }
    }
  }

  default_action {
    type             = "forward"
    order            = var.cp_listener_protocol == "HTTPS" ? 2 : 1
    target_group_arn = aws_lb_target_group.control_panel[0].arn
  }
}


# ECS Task Definition
resource "aws_security_group" "cp_ecs_tasks" {
  count = var.cp_enabled ? 1 : 0

  name_prefix = "${local.cp_service_name}-ecs-"
  description = "ECS task security group for DR Control Panel"
  vpc_id      = local.cp_vpc_id

  ingress {
    description     = "Allow inbound from ALB only"
    from_port       = local.cp_container_port
    to_port         = local.cp_container_port
    protocol        = "tcp"
    security_groups = [aws_security_group.cp_alb[0].id]
  }

  egress {
    description = "Allow HTTPS outbound (DynamoDB, AgentCore, ECR)"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_ecs_task_definition" "control_panel" {
  count = var.cp_enabled ? 1 : 0

  family                   = "${var.project_name}-${local.cp_service_name}"
  network_mode             = "awsvpc"
  requires_compatibilities = ["FARGATE"]
  execution_role_arn       = aws_iam_role.cp_task_execution_role[0].arn
  task_role_arn            = aws_iam_role.cp_task_role[0].arn
  cpu                      = "512"
  memory                   = "1024"

  container_definitions = jsonencode([{
    name                   = local.cp_service_name
    image                  = var.cp_container_image
    cpu                    = 512
    memory                 = 1024
    essential              = true
    readonlyRootFilesystem = true
    portMappings = [{
      containerPort = local.cp_container_port
      hostPort      = local.cp_container_port
      protocol      = "tcp"
    }]
    environment = [
      { name = "EXECUTIONS_TABLE_NAME", value = "${local.state_tables_prefix}-executions" },
      { name = "TASKS_TABLE_NAME", value = "${local.state_tables_prefix}-tasks" },
      { name = "APPROVALS_TABLE_NAME", value = "${local.state_tables_prefix}-approvals" },
      { name = "REGISTRY_TABLE_NAME", value = "dr-application-registry" },
      { name = "AGENT_RUNTIME_ARN", value = aws_bedrockagentcore_agent_runtime.coordinator_agent_runtime.agent_runtime_arn },
      { name = "PLANS_BUCKET", value = module.plans_bucket.name },
      { name = "REGION", value = var.target_region },
      { name = "LOG_LEVEL", value = "INFO" },
      # Auth: verify the ALB-signed identity header came from THIS ALB, and where
      # to send users on logout. Empty in HTTP test mode (no ALB Cognito auth).
      { name = "OIDC_EXPECTED_SIGNER", value = aws_lb.control_panel[0].arn },
      { name = "COGNITO_LOGOUT_URL", value = local.cp_logout_url },
    ]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = local.cp_log_group_name
        awslogs-region        = var.target_region
        awslogs-stream-prefix = "ecs"
      }
    }
    healthCheck = {
      command     = ["CMD-SHELL", "curl -f http://localhost:${local.cp_container_port}/health || exit 1"]
      interval    = 30
      timeout     = 5
      retries     = 3
      startPeriod = 10
    }
  }])
}


# ECS Service
resource "aws_ecs_service" "control_panel" {
  count = var.cp_enabled ? 1 : 0

  name            = local.cp_service_name
  cluster         = aws_ecs_cluster.control_panel[0].id
  task_definition = aws_ecs_task_definition.control_panel[0].arn
  launch_type     = "FARGATE"
  desired_count   = var.cp_desired_count

  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }

  network_configuration {
    subnets          = local.cp_private_subnet_ids
    security_groups  = [aws_security_group.cp_ecs_tasks[0].id]
    assign_public_ip = var.cp_assign_public_ip
  }

  load_balancer {
    target_group_arn = aws_lb_target_group.control_panel[0].arn
    container_name   = local.cp_service_name
    container_port   = local.cp_container_port
  }

  depends_on = [aws_lb_listener.cp_https]
}


# --- Outputs ---

output "control_panel_ecr_repository_url" {
  description = "ECR repository URL for the DR Control Panel image (empty when cp_enabled=false)."
  value       = var.cp_enabled ? aws_ecr_repository.control_panel[0].repository_url : ""
}

output "control_panel_url" {
  description = "URL of the DR Control Panel ALB (empty when cp_enabled=false)."
  value       = var.cp_enabled ? "${lower(var.cp_listener_protocol)}://${aws_lb.control_panel[0].dns_name}" : ""
}
