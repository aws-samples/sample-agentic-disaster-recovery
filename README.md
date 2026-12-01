# Agentic Disaster Recovery

An enterprise Cloud Centre of Excellence (CCOE) typically manages disaster recovery through a manual, multi-step process involving Terraform Cloud, Git operations, and Route 53 updates. This project builds an AI-powered platform that automates the end-to-end DR workflow using a multi-agent architecture. A coordination agent orchestrates specialized sub-agents — readiness (pre-flight checks), infrastructure (imperative AWS operations), and code (Terraform/Git automation) — with human-in-the-loop approval gates for critical operations. The agents are built with the Strands Agents SDK and hosted on Amazon Bedrock AgentCore Runtime. Shared MCP tools (AWS API, Terraform state, CloudFormation, git, approvals) are exposed via an AgentCore Gateway, and the coordination agent invokes each sub-agent directly through **AgentCore Runtime gateway targets** — no intermediary Lambda proxy.

Resource discovery is IaC-agnostic: the readiness agent can pull an application's resource inventory from **Terraform Cloud**, a **Terraform S3 remote-state backend**, or **AWS CloudFormation** stacks — so the platform works for customers regardless of which IaC tool they use.

![Architecture](docs/architecture.png)

---

## Prerequisites

- Linux/Mac based OS (Windows: use WSL or gitbash)
- AWS CLI v2 (authenticated to the target account)
- Terraform CLI
- Python 3.13
- Docker (only if deploying the Control Panel UI)
- A Terraform Cloud account with an API token (optional)

---

## Quick Start — one command

```bash
./deploy.sh
```

On the **first run** this prompts for the required Terraform variables and writes them to `infra/resources/var.tfvars` (gitignored, safe for secrets). On **subsequent runs** it reuses that file. It then packages the agents, optionally builds & pushes the Control Panel UI image, and runs `terraform apply`.

```bash
./deploy.sh --plan-only     # stop after terraform plan (no apply)
./deploy.sh --skip-package  # skip agent packaging, just terraform
./deploy.sh --reconfigure   # re-prompt and overwrite var.tfvars
./deploy.sh --destroy       # tear down the stack (uses the same state bucket)
```

`deploy.sh` creates and manages the Terraform state bucket itself — a per-account `agentic-dr-tf-state-<account_id>` (versioned, encrypted, TLS-only, public access blocked) — and wires it into the backend via `-backend-config`, so no manual state setup is needed. To build the UI image with a non-Docker CLI, set `CONTAINER_CLI` (e.g. `CONTAINER_CLI=finch ./deploy.sh`).

The sections below document each step the script performs, in case you want to run them manually.

---

## Deployment steps

### 1. Terraform variables

Deployment is driven by `infra/resources/var.tfvars`. `deploy.sh` generates it interactively, or copy the template and edit it by hand:

```bash
cp infra/resources/var.tfvars.example infra/resources/var.tfvars
```

| Variable | Required | Description |
|----------|----------|-------------|
| `target_region` | yes | Target AWS region (e.g. `eu-central-1`) |
| `project_name` | yes | Resource name prefix + tag |
| `git_provider` / `git_token` | yes | Code Agent git access (`github` \| `ado` \| `gitlab`) |
| `github_owner` / `ado_org` + `ado_project` / `gitlab_base_url` | conditional | Provider-specific git settings |
| `tfc_token` | no | Terraform Cloud API token (defaults to a placeholder) |
| `infra_writes_enabled`, `dry_run` | no | Behaviour toggles (default `false`) |
| `cp_enabled` | no | Deploy the Control Panel UI (default `false`) |
| `cp_vpc_id`, `cp_public_subnet_ids`, `cp_private_subnet_ids`, `cp_certificate_arn`, `cp_allowed_cidrs`, `cp_desired_count` | conditional | Required when `cp_enabled = true`. `cp_allowed_cidrs` has no permissive default — set it to your operator network/VPN. |
| `cp_cognito_domain_prefix`, `cp_base_url` | no | Cognito hosted-UI domain prefix (defaults to `<project_name>-dr-cp`) and public base URL (defaults to the ALB DNS name) |
| `cp_create_network` | no | Test/demo only: create a VPC+subnets+NAT for the UI instead of supplying `cp_vpc_id`/subnets (default `false`) |

### 2. Package the agents

Each agent is packaged as a zip before deployment. Scripts support `--full` (rebuild with dependencies) or quick mode (swap `.py` files only).

```bash
./app/readiness_agent/package_for_s3.sh --full
./app/coordination_agent/package_for_s3.sh --full
./app/infra_agent/package_for_s3.sh --full
./app/code_agent/package_for_s3.sh --full
```

Packages are written to `infra/resources/artifacts/agents/`.

### 3. Control Panel UI image (only if `cp_enabled = true`)

The UI (`app/dr-control-panel`, FastAPI + HTMX) runs on ECS Fargate behind an ALB. Terraform creates a private ECR repository; the image must be built and pushed before the ECS service starts:

```bash
cd infra/resources
terraform apply -target='aws_ecr_repository.control_panel[0]' -var-file=var.tfvars
ECR_URL=$(terraform output -raw control_panel_ecr_repository_url)
docker build --platform linux/amd64 -t "$ECR_URL:$(date -u +%Y%m%d%H%M%S)" ../../app/dr-control-panel
aws ecr get-login-password --region <region> | docker login --username AWS --password-stdin "${ECR_URL%%/*}"
docker push "$ECR_URL:<tag>"
# then pass -var "cp_container_image=$ECR_URL:<tag>" to the apply below
```

> **Networking & TLS (Control Panel).** The ALB is internet-facing but HTTPS-only (TLS 1.3), restricted to `cp_allowed_cidrs`, with HTTP desync mitigation and Cognito auth. HTTPS (an ACM certificate) is **required** — it's what the ALB uses to terminate TLS and run `authenticate-cognito`. You have two paths:
>
> **Production — bring your own VPC + real certificate:**
> - Supply `cp_vpc_id`, `cp_public_subnet_ids`, `cp_private_subnet_ids` for your governed VPC (leave `cp_create_network = false`, the default).
> - Supply `cp_certificate_arn` for an ACM certificate issued for a domain you own (DNS-validated via a Route 53 hosted zone). Point your domain at the ALB and set `cp_base_url` to that URL.
>
> **Test / burner — let the stack create the network, use a self-signed cert:**
> - Set `cp_create_network = true` to provision a minimal 2-AZ VPC (public + private subnets, IGW, NAT) for the control panel — no need to supply `cp_vpc_id`/subnets.
> - Create a self-signed certificate and use its ARN (browsers will warn — expected; access is still gated by Cognito + `cp_allowed_cidrs`):
>   ```bash
>   CERT_ARN=$(scripts/create_selfsigned_acm.sh --region eu-central-1)
>   # put CERT_ARN into cp_certificate_arn in var.tfvars
>   ```
> This is strictly for testing — never use a self-signed cert for a shared or production deployment.

> **Authentication (Cognito):** the Control Panel does not do its own password login. The ALB authenticates every request against an Amazon Cognito user pool (`authenticate-cognito`), so unauthenticated visitors are redirected to the Cognito hosted UI and never reach the app. The app verifies the ALB-signed identity header on each request, so it is stateless and `cp_desired_count` can be greater than 1. Auth requires the **HTTPS** listener (`cp_listener_protocol = "HTTPS"` with `cp_certificate_arn`); `HTTP` mode is local/test only and has no edge auth. **Self-registration is disabled** — you must create operators explicitly (see step 5).

### 4. Terraform apply

```bash
cd infra/resources
terraform init
terraform apply -var-file=var.tfvars
```

This provisions the AgentCore Runtimes, Gateway, MCP tool Lambdas, DynamoDB state tables, S3 buckets, and — when `cp_enabled = true` — the Control Panel ECS/ALB/ECR stack plus the Cognito user pool.

### 5. Register Control Panel operators (only if `cp_enabled = true`)

Because self-registration is disabled, create a Cognito user for each person **before** they test the UI. Use the helper script (reads the user pool id from the Terraform output):

```bash
# From the repo root, after terraform apply:
scripts/register_cognito_user.sh --email alice@example.com --name "Alice" --group operator
```

`--group` is one of `admin`, `operator`, or `viewer` (default `operator`). `admin` bypasses the per-application `approval_contacts` check; `operator`/`viewer` are ordinary roles. Cognito emails the user a temporary password to set on first login. Pass `--user-pool-id` explicitly if you are not running from a Terraform workspace. See `scripts/register_cognito_user.sh --help` for all options.

---

## Testing Sub-Agents

Each sub-agent can be tested independently via the AgentCore Runtime console or CLI. Use the payloads below as reference.

### Readiness Agent

```json
{
  "prompt": "Run DR readiness checks for the following application:\n\n{\"app_id\": \"mock_app\", \"primary_region\": \"eu-central-1\", \"dr_region\": \"eu-west-1\", \"rpo_hours\": 24, \"git\": {\"git_provider\": \"github\", \"primary_repo\": \"mock_app\", \"dr_repo\": \"mock_app_dr\", \"git_org\": \"agentic-dr\"}, \"iac\": {\"iac_provider\": \"terraform_cloud\", \"tf_organization\": \"agentic-dr\", \"primary_location\": \"mock_app\", \"secondary_location\": \"mock_app_dr\"}}\nTarget region: eu-west-1"
}
```

### Infrastructure Agent

```json
{
  "prompt": "Execute the following operations for app 'mock-app' in preparation for DR failover to eu-west-1:\n\n1. Replicate Secrets Manager secrets to eu-west-1:\n   - Secret: '...' in eu-central-1\n   - Secret: '...' in eu-central-1\n   - Target region: eu-west-1\n   - Use secretsmanager:ReplicateSecretToRegions for each secret.\n\n2. Import ACM certificate in eu-west-1:\n   - Primary region certificate ARN: arn:aws:acm:eu-central-1:123456789012:certificate/example-id\n   - Domain: example.com\n   - Target region: eu-west-1\n   - Use acm:ImportCertificate to provision the certificate in the DR region.\n\nExecute these operations in order. Report status for each."
}
```

### Code Agent

```json
{
  "prompt": "Execute failover for:\n\n- app_id: mock-app\n- primary_region: eu-central-1\n- dr_region: eu-west-1\n- git: {git_provider: github, primary_repo: mock_app, dr_repo: mock_app_dr, git_org: agentic-dr}\n- iac: {iac_provider: terraform_cloud, tf_organization: agentic-dr, primary_location: mock_app, secondary_location: mock_app_dr}\n\nResources missing in DR region (from readiness checks):\n1. VPC: 3 public + 3 private subnets, IGW, 3 NAT gateways, route tables\n2. Security Groups: ALB (443), App (8080 from ALB), DB (5432 from App)\n3. RDS Aurora PostgreSQL: 3 instances, restore from snapshot\n\nValidation policy: reject if plan modifies or deletes any resource in eu-central-1."
}
```

---

## Invoking the Coordination Agent

The coordination agent orchestrates the full DR workflow. Invoke it via the AWS CLI:

```bash
aws bedrock-agentcore invoke-agent-runtime \
  --agent-runtime-arn <COORDINATION_AGENT_RUNTIME_ARN> \
  --region eu-central-1 \
  --payload fileb://payload.json \
  /tmp/response.json
```

Example `payload.json`:

```json
{
  "command": "start_dr",
  "execution_id": "smoke-test-001",
  "app_id": "mock_app",
  "scenario": "annual_test",
  "target_region": "eu-west-1"
}
```

The caller passes only `app_id`, `scenario` and the user-selected `target_region`.
The coordinator enriches the full application metadata (git/IaC config, regions,
RPO, approval contacts) from the `dr-application-registry` DynamoDB table and
derives the MRDR plan location by convention
(`s3://<PLANS_BUCKET>/<app_id>/mrdr-plan.xlsx`), so neither the registry blob nor
`plan_s3_uri` is sent on the invocation.

The response is streamed to `/tmp/response.json`. Monitor execution state in the DynamoDB tables (`executions` and `tasks`).
