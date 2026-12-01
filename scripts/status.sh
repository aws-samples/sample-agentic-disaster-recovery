#!/bin/bash

# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

# Inspect a DR execution's state in DynamoDB.
#
# Usage:
#   bash scripts/status.sh <execution_id>
#   bash scripts/status.sh --list           # list all executions (most recent first)
#   bash scripts/status.sh --list-tasks <execution_id>
#   bash scripts/status.sh --tail-logs <runtime_id>

set -euo pipefail

REGION="${AWS_REGION:-eu-central-1}"
EXEC_TABLE="agenticdr-dr-executions"
TASKS_TABLE="agenticdr-dr-tasks"
APPROVALS_TABLE="agenticdr-dr-approvals"

case "${1:-}" in
  --list)
    echo "=== Recent executions ==="
    aws dynamodb scan --region "$REGION" --table-name "$EXEC_TABLE" \
      --projection-expression "execution_id,#s,app_id,scenario,started_at,ended_at" \
      --expression-attribute-names '{"#s":"status"}' \
      --query 'Items[].{id:execution_id.S,status:status.S,app:app_id.S,scenario:scenario.S,started:started_at.S,ended:ended_at.S}' \
      --output table
    ;;

  --list-tasks)
    EXEC_ID="${2:-}"
    if [ -z "$EXEC_ID" ]; then echo "Usage: $0 --list-tasks <execution_id>"; exit 1; fi
    echo "=== Tasks for $EXEC_ID ==="
    aws dynamodb query --region "$REGION" --table-name "$TASKS_TABLE" \
      --key-condition-expression 'execution_id = :eid' \
      --expression-attribute-values "{\":eid\":{\"S\":\"$EXEC_ID\"}}" \
      --query 'Items[].{task_key:task_key.S,stage:stage.S,status:status.S,routed_to:routed_to.S}' \
      --output table
    ;;

  --tail-logs)
    RUNTIME_ID="${2:-}"
    if [ -z "$RUNTIME_ID" ]; then
      # Auto-detect the coordinator runtime
      RUNTIME_ID=$(aws bedrock-agentcore-control list-agent-runtimes --region "$REGION" \
        --query "agentRuntimes[?contains(agentRuntimeName, 'coordinator')].agentRuntimeId | [0]" \
        --output text)
      echo "Auto-detected coordinator runtime: $RUNTIME_ID"
    fi
    LOG_GROUP="/aws/bedrock-agentcore/runtimes/${RUNTIME_ID}-DEFAULT"
    aws logs tail "$LOG_GROUP" --region "$REGION" --follow --format short
    ;;

  --help|-h|"")
    echo "Usage:"
    echo "  $0 <execution_id>                 # Full summary of one execution"
    echo "  $0 --list                         # List all executions"
    echo "  $0 --list-tasks <execution_id>    # Tasks for one execution"
    echo "  $0 --tail-logs [runtime_id]       # Tail coordinator CloudWatch logs"
    ;;

  *)
    EXEC_ID="$1"
    echo "=== Execution: $EXEC_ID ==="
    aws dynamodb get-item --region "$REGION" --table-name "$EXEC_TABLE" \
      --key "{\"execution_id\":{\"S\":\"$EXEC_ID\"}}" \
      --query 'Item.{status:status.S,app_id:app_id.S,scenario:scenario.S,stage:current_stage.S,sno:current_sno.N,started:started_at.S,ended:ended_at.S}' \
      --output table

    echo ""
    echo "=== Tasks by status ==="
    aws dynamodb query --region "$REGION" --table-name "$TASKS_TABLE" \
      --key-condition-expression 'execution_id = :eid' \
      --expression-attribute-values "{\":eid\":{\"S\":\"$EXEC_ID\"}}" \
      --query 'Items[].{task_key:task_key.S,stage:stage.S,status:status.S,routed_to:routed_to.S}' \
      --output table

    echo ""
    echo "=== Pending approvals ==="
    aws dynamodb scan --region "$REGION" --table-name "$APPROVALS_TABLE" \
      --filter-expression 'executionId = :eid' \
      --expression-attribute-values "{\":eid\":{\"S\":\"$EXEC_ID\"}}" \
      --query 'Items[].{id:approval_id.S,status:status.S,type:action_type.S,desc:action_description.S}' \
      --output table 2>/dev/null || echo "(none)"
    ;;
esac
