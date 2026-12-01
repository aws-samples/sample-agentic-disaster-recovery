# Sample Agent

A template agent for the Agentic DR platform. Use this as a starting point to build new sub-agents that run on Bedrock AgentCore.

## Agents

| Agent | Status | Description |
|-------|--------|-------------|
| **Coordination** | Implemented | Orchestrates the end-to-end DR workflow. Invokes sub-agents in sequence (readiness → infra → code → validation), manages state in DynamoDB, enforces human approval gates, handles failures and retries. |
| **Readiness** | Implemented | Pre-flight read-only checks. Pulls Terraform Cloud state to discover resources, then verifies DR prerequisites: backups within RPO, secrets replicated, certificates available, quotas sufficient, network config in place. |
| **Infra** | Implemented | Executes write AWS API operations outside Terraform: stop/start EC2 instances, replicate secrets, import certificates, trigger on-demand backups. All destructive operations require approval gates. |
| **Code** | Implemented | Automates the CCOE Terraform process: clones repos, generates MRDR `.tf` files, creates branches and PRs, validates plans, and merges on approval to trigger `terraform apply`. |
| **Validation** | Planned | Post-deployment checks on resources, endpoints, and correct functioning of the failed-over applications. Acts like canaries — verifies the DR site is actually working (HTTP health checks, DB connectivity, resource state). |
| **Verification** | Planned | Checks the correct actions of the other agents. Audits whether the readiness, infra, and code agents performed their steps correctly and produced the expected outcomes. |
| **Cost Optimization** | Planned | Estimates and reports DR cost impact. Identifies unused resources left running in the inactive site (e.g., EC2 instances, RDS clusters still up in primary after failover) and recommends cleanup. |
| **Monitoring** | Planned | Watches for DR trigger events (outages, health degradation) and monitors post-DR health. Combines AWS Health API, CloudWatch alarms, and application metrics to detect when failover is needed and confirm recovery. |
| **Dependency** | Planned | Maps application dependencies for failover ordering. Discovers upstream/downstream relationships between applications to determine the correct sequence for multi-app DR (e.g., databases before APIs, shared services before consumers). |
| **Notification** | Planned | Alerts stakeholders at each workflow stage via a messaging platform. Sends structured messages for workflow start, approval gates, step completions, failures, and final status to configured channels/webhooks. |

## Getting Started

### 1. Create your agent repo and rename

```bash
# Copy the sample_agent folder to your new agent name
cp -r app/sample_agent app/<your_agent_name>

# Rename the main Python file
mv app/<your_agent_name>/sample_agent.py app/<your_agent_name>/<your_agent_name>.py

# Update references inside the files:
# - Dockerfile CMD: replace "sample_agent" with your agent name
# - package_for_s3.sh: replace "sample_agent" with your agent name
# - The entrypoint metadata in the .py file: sub_agent_name
```

Key files to update:
- `<your_agent_name>.py` — system prompt, allowed tools, output format
- `Dockerfile` — CMD module name
- `package_for_s3.sh` — ZIP_FILE name
- `requirements.txt` — add any extra dependencies

## Structure

```
sample_agent/
├── sample_agent.py              # Agent entrypoint — system prompt + tool config
├── requirements.txt             # Python dependencies
├── Dockerfile                   # Container build (for ECR-based deployment)
├── package_for_s3.sh            # Package as zip for AgentCore S3 deployment
├── .dockerignore
└── utils/
    └── streamable_http_sigv4.py # MCP client with SigV4 auth for AgentCore gateway
```

### Key components in `sample_agent.py`

| Component | Purpose |
|-----------|---------|
| `BedrockAgentCoreApp` | Runtime wrapper — handles AgentCore lifecycle |
| `MCPClient` | Connects to the MCP gateway to access remote shared tools |
| `@tool` functions | Local tools — bundled with the agent, no external deployment needed |
| `BedrockModel` | LLM provider (Claude Sonnet via Bedrock) |
| `base_system_prompt` | Agent instructions — defines behavior and tool restrictions |
| `@app.entrypoint` | The function AgentCore calls when the agent is invoked |
| `_ALLOWED_REMOTE_TOOLS` | Whitelist of remote MCP tools this agent can use |
| `all_tools = mcp_tools + [local_tools]` | Combines remote + local tools for the agent |

## 1. Test Locally

### Prerequisites

- Python 3.13
- AWS credentials for account used

### Setup

```bash
cd app/sample_agent
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### Run

```bash
REGION=eu-central-1 \
MCP_URL=<gateway_url> \
.venv/bin/python sample_agent.py
```

The agent starts an HTTP server on port 8080. Test with:

```bash
curl -X POST http://localhost:8080/invoke \
  -H "Content-Type: application/json" \
  -d '{"prompt": "Describe the EC2 instances in eu-central-1"}'
```

> **Note**: Local testing requires the MCP gateway to be reachable. Get the gateway URL from the AWS console


## 2. Package for S3

The agent is deployed to AgentCore as a zip file uploaded to S3.

### Full build (first time or dependency changes)

```bash
./package_for_s3.sh --full
```

### Quick update (code changes only)

```bash
./package_for_s3.sh
```

## 3. Upload to S3

```bash
aws s3 cp \
../../infra/resources/artifacts/agents/sample_agent.zip \
  s3://agenticdr-artifacts-<account-id>/sample_agent.zip \
  --region eu-central-1
```

> Get the artifacts bucket name from: `cd infra/resources && terraform output artifacts_bucket_name`

## 4. Deploy in AgentCore (Console)

1. Go to **Bedrock → AgentCore → Agent Runtimes** in the AWS Console (eu-central-1)
2. Click **Create agent runtime**
3. Configure:
   - **Name**: `yourname_sample_agent_runtime`
   - **IAM Role**: Create or select a role with:
     - `bedrock:InvokeModel` (for Claude)
     - `bedrock-agentcore:*` (for MCP gateway access)
     - `logs:CreateLogGroup`, `logs:DescribeLogStreams` (for CloudWatch)
     - `cloudwatch:PutMetricData` (for metrics)
   - **Code configuration**:
     - Runtime: `PYTHON_3_13`
     - Entry point: `sample_agent.py`
     - S3 bucket: the artifacts bucket
     - S3 key: `sample_agent.zip`
   - **Environment variables**:
     - `MCP_URL` = the AgentCore gateway URL
     - `REGION` = `eu-central-1`
   - **Network**: `PUBLIC`
4. Click **Create**
5. Wait for status to become **READY**

### IAM Trust Policy for the Runtime Role

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": { "Service": "bedrock-agentcore.amazonaws.com" },
    "Action": "sts:AssumeRole"
  }]
}
```

## 5. Test on AWS

Once the runtime is READY, invoke it via the CLI:

```bash
AWS_PROFILE=<your-profile> aws bedrock-agentcore invoke-agent-runtime \
  --agent-runtime-arn "arn:aws:bedrock-agentcore:eu-central-1:123456789012:runtime/<your-runtime-id>" \
  --payload '{"prompt": "Describe the EC2 instances in eu-central-1"}' \
  --region eu-central-1 \
  output.json

cat output.json
```

Or test via the **AgentCore Console**:
1. Navigate to your runtime
2. Find the Endpoints section and select "DEFAULT"
3. Click **Test endpoint** 
4. Enter a prompt and click **Run**
5. View the response and tool call traces

### Verify in CloudWatch

Logs appear in: `/aws/bedrock-agentcore/runtimes/<runtime-name>`

```bash
AWS_PROFILE=<your-profile> aws logs tail \
  "/aws/bedrock-agentcore/runtimes/agenticdr_sample_agent_runtime" \
  --follow --region eu-central-1
```

## Customizing

### Adding local tools

Define new tools directly in your agent file using the `@tool` decorator:

```python
@tool
def my_custom_tool(param1: str, param2: str = "") -> str:
    """Description of what this tool does (the LLM reads this).

    Args:
        param1: Description of first parameter (required).
        param2: Description of second parameter (optional).

    Returns:
        JSON string with the result.
    """
    result = {"output": f"did something with {param1}"}
    return json.dumps(result)
```

Then add it to the tools list in the entrypoint:

```python
all_tools = mcp_tools + [sample_tool, my_custom_tool]
```

Local tools are bundled with the agent zip — no Lambda or gateway registration needed.

### Remote tools (via MCP Gateway)

Update `_ALLOWED_REMOTE_TOOLS` to whitelist which gateway tools your agent can use:

```python
_ALLOWED_REMOTE_TOOLS = {"call_aws_api", "call_tf_cloud_api"}
```

Available remote tools on the gateway:
- `call_aws_api` — read-only AWS API calls
- `call_aws_api_write` — write AWS API calls (allowlisted operations)
- `call_tf_cloud_api` — Terraform Cloud state access
- `git_operation` — git operations (clone, branch, commit, PR)
- `request_approval` — human-in-the-loop approval gate

### Other customizations

- **System prompt**: Edit `base_system_prompt` to define your agent's behavior
- **Model**: Change `model_id` to use a different Claude model (see below)
- **Dependencies**: Add to `requirements.txt` and run `./package_for_s3.sh --full`

### Custom model provider

The default uses `BedrockModel` for Claude via Bedrock. To use a different LLM provider, create a custom model class that implements the Strands `Model` interface:

```python
from strands.types.models import Model
from strands.types.content import ContentBlock, Messages
from typing import Any

class CustomModel(Model):
    """Custom model provider for Strands Agent."""

    def __init__(self, api_key: str, model_name: str = "default"):
        self.api_key = api_key
        self.model_name = model_name

    @property
    def config(self) -> dict:
        return {"model_id": self.model_name}

    def format_request(self, messages: Messages, tool_specs: list[dict] | None = None, system_prompt: str | None = None, **kwargs) -> dict:
        """Format the request payload for your provider's API."""
        return {
            "model": self.model_name,
            "messages": messages,
            "tools": tool_specs,
            "system": system_prompt,
        }

    def format_chunk(self, event: dict) -> dict:
        """Parse a streaming chunk from your provider into Strands format."""
        # Map your provider's response format to Strands content blocks
        return event

    def stream(self, request: dict) -> Any:
        """Send the request and yield streaming response chunks."""
        # Call your provider's API and yield chunks
        import httpx
        with httpx.stream("POST", "https://your-provider/v1/chat", json=request,
                          headers={"Authorization": f"Bearer {self.api_key}"}) as response:
            for chunk in response.iter_lines():
                yield self.format_chunk(chunk)
```

Then use it in your agent:

```python
model = CustomModel(api_key=os.environ["CUSTOM_API_KEY"], model_name="my-model")

agent = Agent(
    model=model,
    tools=all_tools,
    system_prompt=base_system_prompt,
)
```

Built-in providers available in `strands.models`:
- `BedrockModel` — Amazon Bedrock (Claude, Titan, Mistral, etc.)
- `OllamaModel` — Local Ollama models
- `LiteLLMModel` — Any provider via LiteLLM (OpenAI, Anthropic, Cohere, etc.)

See [Strands Agents SDK docs](https://github.com/strands-agents/sdk-python) for the full `Model` interface specification.

## References

- [Strands Agents Python QuickStart](https://strandsagents.com/docs/user-guide/quickstart/python)
- [Strands Agents Custom Model Provider](https://strandsagents.com/docs/user-guide/concepts/model-providers/custom_model_provider/)
- [Deploy a Python Strands Agent to AgentCore](https://strandsagents.com/docs/user-guide/deploy/deploy_to_bedrock_agentcore/python/) 
- [Bedrock AgentCore Documentation](https://docs.aws.amazon.com/bedrock-agentcore/)
