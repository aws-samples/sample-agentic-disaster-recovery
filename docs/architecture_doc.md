# Agentic DR – Architecture

## High-Level Design

```
┌─────────────────────────────────────────────────────────────┐
│                    the Control Panel UI: Control Panel (UI)                   │
│              React+Vite or FastAPI+HTMX (TBD)               │
│              Deployed on ECS Fargate                         │
│                                                              │
│   - Trigger DR (select app, target region)                   │
│   - Real-time workflow progress                              │
│   - Agent execution traces                                   │
│   - Approval gates (plan diff view + approve/reject)         │
└──────────────────────┬──────────────────────────────────────┘
                       │ WebSocket / SSE
┌──────────────────────▼──────────────────────────────────────┐
│              the coordinator: Coordination Agent (Orchestrator)           │
│         Strands Agent on Bedrock AgentCore Runtime            │
│                                                              │
│  Failover Workflow:                                          │
│  1. Receive DR trigger (app_id, target_region)               │
│  2. Invoke Readiness Agent ──► gate: pass/fail               │
│  3. Invoke Infra Agent    ──► stop primary EC2s (approval)   │
│  4. Invoke Infra Agent    ──► on-demand backup               │
│  5. Invoke Code Agent     ──► generate MRDR TF, PR, plan     │
│     ──► gate: human approval (PR)                            │
│  6. Invoke Code Agent     ──► merge PR to apply              │
│  7. Invoke Validation Agent ──► verify DR deployment         │
│  8. Report completion / rollback on failure                   │
│                                                              │
│  Sub-agents invoked via agents-as-tools pattern              │
│  Failures: retry + escalation to UI                          │
│                                                              │
│  (Optional) State: DynamoDB workflow table for resumability,  │
│  audit trail, and UI progress tracking                       │
└──┬──────────┬──────────┬──────────┬─────────────────────────┘
   │          │          │          │
   ▼          ▼          ▼          ▼
┌──────┐ ┌────────┐ ┌────────┐ ┌──────────┐
│ the readiness agent  │ │  the code agent   │ │  the infra agent   │ │   the validation agent    │
│Readi-│ │ Code   │ │ Infra  │ │Validation│
│ness  │ │ Agent  │ │ Agent  │ │  Agent   │
│Agent │ │        │ │        │ │          │
└──┬───┘ └───┬────┘ └───┬────┘ └────┬─────┘
   │         │          │           │
   ▼         ▼          ▼           ▼
AWS APIs  Git/TF     AWS APIs    AWS APIs
(read)    Cloud      (write)     (read) +
                                 App-level
```

## Requirements

| No  | MoSCoW | Description                                                                                                                                                                                                    |
| --- | ------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| the coordinator | M      | Coordination – Orchestrate end-to-end DR workflow, delegate to sub-agents, manage state, handle failures, enforce human approval gates                                                                         |
| the readiness agent | M      | Readiness – Verify DR prerequisites (read-only): backups within RPO, secrets replicated, certs available, quotas sufficient, network config in place. Hands off to the infra agent for any remediation actions.            |
| the code agent | M      | Code – Automate CCOE Terraform process: clone repo, generate MRDR TF files, branch, commit, PR, validate plan, merge to apply. Git and TF Cloud operations only.                                               |
| the infra agent | M      | Infrastructure – Execute write AWS API operations: stop/start EC2 instances, replicate secrets, import certificates, trigger on-demand backups. All write operations require approval gates.                   |
| the validation agent | M      | Validation – Post-deployment verification: verify resources created in DR, HTTP health checks on application endpoints, database integrity checks, FSx restore verification, firewall connectivity (AWS-side). |
| the Control Panel UI | M      | Control Panel – UI to trigger DR, view progress, see traces, approve infra changes                                                                                                                             |

## Application Registry

Lightweight DynamoDB table mapping UI app selection to its Git and Infrastructure-as-Code configuration. The IaC state (TF Cloud workspace, S3 Terraform state, or CloudFormation/CDK stack) remains the source of truth for which AWS resources the app uses – no need to duplicate that inventory.

```json
{
  "app_id": "example-app",
  "business_unit": "finance",
  "primary_region": "eu-central-1",
  "dr_region": "eu-west-1",
  "rpo_hours": 24,
  "approval_contacts": ["owner@example.com"],
  "git": {
    "git_provider": "github",
    "primary_repo": "example-app",
    "dr_repo": "example-app-dr",
    "git_org": "agentic-dr"
  },
  "iac": {
    "iac_provider": "terraform_cloud",
    "tf_organization": "agentic-dr",
    "primary_location": "example-app-prod",
    "secondary_location": "example-app-dr"
  }
}
```

The `git` and `iac` objects are provider-tagged so the asset supports multiple Git hosts (GitHub/GitLab/Azure DevOps) and IaC tools (Terraform, Terraform Cloud, CloudFormation, CDK). `primary_location`/`secondary_location` mean an S3 state bucket, a TFC workspace, or a stack ARN depending on `iac_provider`.

At trigger time:
1. UI selects an app and the user picks the `target_region` → UI invokes the coordinator with just `app_id` + `scenario` + `target_region`
2. Coordination Agent **enriches** the full registry entry by reading this table by `app_id` (single source of truth)
3. Readiness Agent uses the `iac` config to pull state → extracts resource inventory → runs checks
4. Code Agent uses the `git` config → clones the right repo and works against the right IaC location

This table also serves as the data source for the Control Panel UI "select application" dropdown.

## Agent Breakdown

### Coordinator – Coordination Agent

- **Framework**: Strands Agents SDK (Python)
- **Hosting**: Bedrock AgentCore Runtime
- **Pattern**: Agents-as-tools – each sub-agent is a callable tool
- **Transport**: sub-agents are exposed to the coordinator as **AgentCore Runtime gateway targets** (`target_configuration.http.agentcore_runtime`). The AgentCore Gateway invokes each sub-agent runtime directly; there is no intermediary Lambda proxy.
- **Failover Workflow**:
  1. Receive DR trigger with `app_id` and `target_region`
  2. Call Readiness Agent → if any check fails, halt and report
  3. Call Infra Agent → stop EC2 instances in primary (requires approval)
  4. Call Infra Agent → trigger on-demand backup of primary resources
  5. Call Code Agent → generate MRDR TF files, create PR, trigger plan
  6. **Human approval gate** → pause, surface plan diff to UI, wait for approve/reject
  7. On approval → Code Agent merges PR to apply (includes R53 changes via TF)
  8. Call Validation Agent → verify all resources in DR, health checks, DB integrity
  9. Report completion
- **Failback Workflow**:
  1. Call Validation Agent → verify backups completed in secondary
  2. Call Infra Agent → stop resources in secondary (requires approval)
  3. Call Code Agent → generate failback TF (delete secondary, restore primary), PR, plan, validate
  4. **Human approval gate** → surface plan diff
  5. On approval → Code Agent merges PR to apply
  6. Call Infra Agent → secrets/certs replication to primary if needed
  7. Call Validation Agent → verify resources in primary, DB integrity, health checks
  8. **Go/no-go gate** → human approval
  9. If GO → Code Agent deletes secondary resources via TF
  10. Report completion
- **Failure handling**: per-step retry with exponential backoff, rollback sequence on unrecoverable failure, escalation to UI
- **Human-in-the-loop**: agent writes approval request (with plan diff, PR URL) to a shared state. UI renders it. On approve/reject, agent resumes or aborts. Prototype uses polling; production could use DDB Streams + Lambda callback.

### Readiness Agent – Readiness Agent

**Design principle**: strictly read-only. One generic AWS API tool so the agent scales to any application without code changes. The LLM decides which services and operations to check based on the application metadata it receives. If a readiness check fails and remediation is needed (e.g., secrets not replicated), the readiness agent reports the failure and the coordinator Coordination hands off to Infra Agent for the write operation.

Tools:

| Tool | Description |
|------|-------------|
| `call_aws_api` | Generic boto3 caller – any service, **read-only operations only**. Takes `service`, `operation`, `parameters`, `region` as inputs. Restricted to read-only operations (describe*, list*, get*) via allowlist. |
| `call_tf_cloud_api` | Read Terraform state to discover which AWS resources/services the application uses. Supports two backends via `source`: `tfc` (Terraform Cloud – full run/plan support) or `s3` (Terraform S3 remote-state backend – `get_state` only, reads a `.tfstate` object from a bucket/key). Read-only. |
| `call_cfn_api` | Read-only CloudFormation caller (`DescribeStacks`, `ListStackResources`, `GetTemplate`, etc.) for customers who use CloudFormation instead of Terraform. Discovers the AWS resources an application's stack(s) provision. |

The Coordination Agent passes the registry entry at invocation. The Readiness Agent then discovers the resource inventory from whichever IaC the app uses:
1. Pulls the state/inventory — Terraform Cloud state, an S3 remote-state object, or CloudFormation stack resources
2. Extracts the resource inventory (which services, resource IDs, regions)
3. Uses `call_aws_api` to run checks against those resources

The Readiness Agent then autonomously decides which checks to run, e.g.:
- **AWS Health**: `health:DescribeEvents` – check for ongoing outages in both regions
  > **Note**: AWS Health API requires a Business, Enterprise On-Ramp, or Enterprise Support plan. A demo account without a support plan throws `SubscriptionRequiredException`; production accounts on a qualifying plan will have access. For demo purposes the agent reports this as a WARN and continues. Mock failure events can be injected later if needed for demo scenarios.
- **Backups**: `backup:ListRecoveryPointsByResource` or `rds:DescribeDBSnapshots` – verify cross-region snapshots within RPO
- **Secrets**: `secretsmanager:ListSecrets` in DR region – verify replication exists
- **Certificates**: `acm:ListCertificates` in DR region – verify certs available
- **Quotas**: `service-quotas:GetServiceQuota` – confirm capacity for the app's compute services
- **Network**: `ec2:DescribeVpcs`, `ec2:DescribeSubnets`, `ec2:DescribeSecurityGroups`, `ds:DescribeDirectories` – verify DR region network config

Returns structured readiness report (JSON) with pass/fail per check and remediation suggestions.

**Scalability**: when a new application uses a service the agent hasn't seen before (e.g. ElastiCache, ECS, Lambda), no code changes needed. The agent already knows the AWS APIs and will call the right operations.

Design notes:
- Firewall rules are hard to verify beforehand – an ITSM system could be queried for existing requests, though such APIs are often limited
- Snapshot ID is provided to TF or TF picks the latest created
- Primary region is not redeployed, only verified for MRDR readiness (e.g. cross-region backups enabled)

### Code Agent – Code Agent

Automates the current manual CCOE Terraform process using a **two-repo pattern**. Each application has a primary repo (reference only) and a DR repo (where MRDR files are committed). Strictly handles git and Terraform Cloud operations — no direct AWS API calls. The agent decides the sequence of git operations autonomously.

**Two-repo pattern**: The primary repo contains the app's production Terraform. The DR repo is a separate, pre-created repo for DR-region infrastructure. The code agent reads the primary repo for structure/conventions but only commits to the DR repo. This avoids blast radius on production and removes dependency on primary-region TF state during failover.

Tools:

| Tool | Description |
|------|-------------|
| `git_operation` | Generic git/CI tool (provider-agnostic: GitHub, ADO, GitLab). Operations: `clone`, `branch`, `commit`, `push`, `create_pr`, `merge_pr`, `list_files`, `get_file`, `validate_plan`. Takes `operation`, `repo_url` (repo name only, owner configured server-side), and operation-specific params. The `validate_plan` operation parses TF plan JSON output and validates against a policy passed by the coordinator (e.g., "reject if plan deletes/updates primary region resources" for failover, or "reject if plan deletes/updates secondary region resources" for failback). |
| `call_tf_cloud_api` | Read Terraform Cloud DR workspace state to discover pre-existing resources (e.g., VPC in warmer DR plans). Does NOT read primary workspace — that's already done by readiness agent. Can also trigger runs and read plan output. |
| `request_approval` | Writes approval request (PR URL + summary) to DynamoDB and returns immediately with an `approval_id`. Does NOT poll — the coordination agent or UI handles status checking asynchronously. |
| `check_r53_module` | Parse TF files in the app repo to verify R53 record is in a separate module (not embedded in EC2). Git/file parsing, not an AWS API call. Run before generating MRDR files. |

Agent workflow (decided by the LLM, not hardcoded):
1. Read DR workspace state (TF Cloud) → identify what already exists
2. Clone primary repo → inspect structure, naming conventions, module patterns (reference only)
3. Clone DR repo → see existing files
4. Generate MRDR `.tf` files only for missing resources → create branch → commit → create PR (triggers `terraform plan`)
5. Validate plan against policy from the coordinator
6. Request approval (async) → return approval_id
7. On approval (checked externally) → merge PR (triggers `terraform apply`)

**Note on R53**: Route53 changes are managed via Terraform (not direct API calls), so R53 updates are part of the Code Agent's TF workflow. The old DNS Agent has been removed — an external DNS appliance is not a concern where it simply points to R53 records, and direct R53 API manipulation is not needed.

Key design details:
- A new file is created for each resource for MRDR
- Sometimes an R53 record is incorporated into the EC2 module – it is moved to a separate module as part of readiness
- Stopping all EC2s in primary requires approval by the application owner (handled by Infra Agent)
- EBS import → add to AMI → create EC2 from AMI

### Infra Agent – Infra Agent

Executes write AWS API operations that are not managed through Terraform. These are imperative actions (stop/start instances, replicate secrets, import certificates, trigger backups) that happen outside the TF workflow. **All write operations require approval gates or strict operation allowlists.**

Tools:

| Tool | Description |
|------|-------------|
| `call_aws_api_write` | Generic boto3 caller for **write operations**. Takes `service`, `operation`, `parameters`, `region` as inputs. Restricted to an explicit allowlist of permitted write operations (e.g., `ec2:StopInstances`, `ec2:StartInstances`, `backup:StartBackupJob`, `secretsmanager:ReplicateSecretToRegions`, `acm:ImportCertificate`, `iam:UploadServerCertificate`). |
| `call_aws_api` | Read-only boto3 caller (same as F02). Used as a fallback when a write operation fails with ResourceNotFoundException — the agent can list resources to find the correct identifier and retry. |
| `request_approval` | Pauses workflow, writes approval request to DynamoDB `approvals` table, polls until APPROVED/REJECTED (5s interval, 10min timeout). Used before destructive operations (e.g., stopping EC2 instances). |

Operations this agent handles:
- **Stop/Start EC2 instances** in primary or secondary region (with approval)
- **Trigger on-demand backups** via `backup:StartBackupJob`
- **Replicate secrets** to DR region via `secretsmanager:ReplicateSecretToRegions`
- **Import TLS certificates** to DR region via `acm:ImportCertificate`, `iam:UploadServerCertificate`
- **Disable/enable auto-scheduling** if not managed via TF

Key implementation notes:
- The agent attempts writes first with given parameters; only falls back to read-only lookups if a write fails with ResourceNotFoundException (Terraform often appends random suffixes to resource names)
- `ReplicateSecretToRegions` must target the **source region** (where the secret exists), not the DR region. The `AddReplicaRegions` parameter specifies the target.
- Approval flow: Lambda writes to DynamoDB → UI reads pending approvals → user approves/rejects → Lambda polls and resumes

### Validation Agent

Post-deployment verification agent. Runs after infrastructure has been deployed to DR (or restored to primary during failback) to confirm everything is working correctly. Combines read-only AWS API checks with application-level testing.

Tools:

| Tool | Description |
|------|-------------|
| `call_aws_api` | Same generic boto3 read-only caller as the readiness agent. Used to verify resources exist and are in the expected state (e.g., EC2 running, RDS available, FSx restored). |
| `http_health_check` | Makes HTTP/HTTPS requests to application endpoints and validates response (status code, body content). Used to verify landing pages are accessible in the DR region. |
| `db_integrity_check` | Connects to a database (SQL Server) and runs integrity queries. Returns pass/fail with details. |
| `call_tf_cloud_api` | Read TF Cloud workspace state to get expected resource list for comparison against actual state. Read-only. |

Checks this agent performs:
- **Resource verification**: all expected resources exist in DR region and are in correct state
- **FSx restore verification**: FSx file system restored and accessible
- **Database availability**: SQL Server databases available and accepting requests
- **Database integrity**: run integrity checks against restored databases
- **Application health**: HTTP health checks on landing pages / application endpoints
- **Firewall connectivity**: verify AWS-side security groups and NACLs allow expected traffic (an external firewall appliance cannot be verified from AWS)
- **DNS propagation**: verify R53 records resolve to DR region resources

Returns structured validation report (JSON) with pass/fail per check.

### Control Panel UI – Control Panel (UI)

- **Framework**: React+Vite or FastAPI+HTMX (TBD)
- **Deployment**: ECS Fargate
- **Features**:
  - DR trigger form (select application, target region)
  - Real-time workflow progress (WebSocket/SSE from agent state)
  - Agent execution traces (Bedrock AgentCore Observability)
  - Approval gate UI: shows TF plan diff, confirms no primary modifications, PR link, approve/reject buttons
  - Readiness report dashboard
  - Validation report dashboard
- **Post-DR**: suggestion: – generate document with details on DR test done
- **Authentication (Cognito + ALB)**: the ALB authenticates every request against an Amazon Cognito user pool (`authenticate-cognito` listener action) and injects a signed identity JWT (`x-amzn-oidc-data`) that the app verifies (ES256 signature against the regional ELB public key, algorithm pinned, signing-ALB ARN checked). There is no password login or in-process session state in the app, so it scales horizontally. Self-registration is disabled (`allow_admin_create_user_only`); operators are provisioned with `scripts/register_cognito_user.sh`, and roles come from Cognito groups (`admin`/`operator`/`viewer`). Requires the HTTPS listener; HTTP mode is local/test only.

## Human-in-the-Loop

Three approval gates identified:

1. **Stop primary instances** – Infra Agent requests approval from application owner before stopping EC2s in primary
2. **Infrastructure apply** – Code Agent requests approval before merging PR that triggers `terraform apply`
3. **Go/no-go (failback)** – after Validation Agent confirms DR resources are healthy, human decides whether to proceed with failback cleanup

Flow (async — non-blocking):
- Agent calls `request_approval` which writes the approval request (with context: action description, plan diff, PR URL) to DynamoDB and **returns immediately** with an `approval_id`
- Agent returns its execution report including the `approval_id` and status `AWAITING_APPROVAL`
- UI polls or subscribes to the approval table, surfaces the request to the application owner
- Owner reviews and clicks Approve or Reject
- Coordination Agent (F01) checks approval status and invokes the next step (e.g., calls Code Agent again to merge, or calls Infra Agent to proceed)

**Why async**: The previous polling approach (agent blocks waiting for approval) caused MCP connection timeouts — the agent makes many tool calls before reaching the approval gate, and the long-polling Lambda exceeded the HTTP session lifetime. Async decouples the approval wait from the agent execution.

Implementation:
- `request_approval` Lambda: writes to DynamoDB `agenticdr-approvals` table with status=PENDING, returns `approval_id` immediately
- UI or CLI: updates the DynamoDB item to APPROVED/REJECTED
- Coordination Agent: checks status via a lightweight `check_approval` call before invoking the next agent step

## Tech Stack

| Component | Technology |
|---|---|
| Agent framework | Strands Agents SDK (Python) |
| Agent hosting | Bedrock AgentCore Runtime |
| LLM | Claude Sonnet via Bedrock |
| UI | React+Vite or FastAPI+HTMX (TBD), on ECS Fargate |
| IaC (existing) | Terraform + Terraform Cloud |
| Observability | AgentCore Observability + CloudWatch |
| State (optional) | DynamoDB workflow table |

## Project Structure

```
agentic-dr/
├── app/
│   ├── readiness_agent/            # Pre-flight checks (read-only) — deployed
│   │   ├── readiness_agent.py      # Agent entrypoint (Strands + AgentCore)
│   │   ├── utils/                  # Shared utilities (SigV4 MCP client)
│   │   ├── requirements.txt
│   │   ├── pyproject.toml
│   │   ├── Dockerfile
│   │   ├── buildspec.yml
│   │   └── package_for_s3.sh       # Build script (--full for deps, default swaps .py only)
│   ├── infra_agent/                # Write AWS API operations — deployed
│   │   ├── infra_agent.py          # Agent entrypoint (Strands + AgentCore)
│   │   ├── utils/                  # Shared utilities (SigV4 MCP client)
│   │   ├── requirements.txt
│   │   ├── pyproject.toml
│   │   ├── Dockerfile
│   │   ├── buildspec.yml
│   │   └── package_for_s3.sh
│   ├── call_aws_api_tool/          # Lambda: read-only AWS API (readiness, validation, infra fallback)
│   ├── call_aws_api_write_tool/    # Lambda: write AWS API with allowlist (infra)
│   ├── call_tf_cloud_api_tool/     # Lambda: Terraform state (Terraform Cloud or S3 backend) (readiness, code, validation)
│   ├── call_cfn_api_tool/          # Lambda: read-only CloudFormation (resource discovery for non-Terraform customers)
│   ├── request_approval_tool/      # Lambda: DynamoDB-backed approval gate (code, infra)
│   ├── coordination_agent/         # Orchestrator (implemented)
│   ├── code_agent/                 # Git + terraform operations (planned)
│   ├── validation_agent/           # Post-deploy verification (planned)
│   └── ui/                         # Control Panel UI (FastAPI prototype)
├── infra/
│   ├── resources/                  # Terraform for deploying the platform
│   │   ├── readiness_agent.tf      # AgentCore Runtime for the readiness agent
│   │   ├── infra_agent.tf          # AgentCore Runtime for the infra agent
│   │   ├── mcp_tools.tf            # Lambda tools + DynamoDB approvals table
│   │   ├── gateway.tf              # AgentCore Gateway + tool targets
│   │   ├── artifacts.tf            # S3 bucket + agent zip uploads
│   │   └── artifacts/agents/       # Packaged agent zips
│   └── modules/                    # Reusable TF modules (lambda, vpc, etc.)
├── docs/
└── README.md
├── docs/
└── README.md
```

