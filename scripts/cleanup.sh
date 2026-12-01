#!/bin/bash

# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

# Delete DR execution state from DynamoDB.
#
# Usage:
#   bash scripts/cleanup.sh <execution_id>       # Delete one execution + its tasks + its approvals
#   bash scripts/cleanup.sh --all                # Delete ALL executions + tasks + approvals (with prompt)
#   bash scripts/cleanup.sh --all --yes          # Skip the confirmation prompt

set -euo pipefail

REGION="${AWS_REGION:-eu-central-1}"
EXEC_TABLE="agentic-dr-dr-executions"
TASKS_TABLE="agentic-dr-dr-tasks"
APPROVALS_TABLE="agentic-dr-dr-approvals"

delete_execution() {
  local exec_id="$1"
  local deleted_tasks=0
  local deleted_approvals=0

  echo "Deleting execution $exec_id..."

  # Delete all tasks for this execution (composite key: execution_id + task_key).
  local task_keys
  task_keys=$(aws dynamodb query --region "$REGION" --table-name "$TASKS_TABLE" \
    --key-condition-expression 'execution_id = :eid' \
    --expression-attribute-values "{\":eid\":{\"S\":\"$exec_id\"}}" \
    --projection-expression 'task_key' \
    --query 'Items[].task_key.S' --output text 2>/dev/null || echo "")

  for task_key in $task_keys; do
    aws dynamodb delete-item --region "$REGION" --table-name "$TASKS_TABLE" \
      --key "{\"execution_id\":{\"S\":\"$exec_id\"},\"task_key\":{\"S\":\"$task_key\"}}" \
      >/dev/null
    deleted_tasks=$((deleted_tasks + 1))
  done

  # Delete all approvals for this execution (scan by executionId attribute).
  local approval_ids
  approval_ids=$(aws dynamodb scan --region "$REGION" --table-name "$APPROVALS_TABLE" \
    --filter-expression 'executionId = :eid' \
    --expression-attribute-values "{\":eid\":{\"S\":\"$exec_id\"}}" \
    --projection-expression 'approval_id' \
    --query 'Items[].approval_id.S' --output text 2>/dev/null || echo "")

  for approval_id in $approval_ids; do
    aws dynamodb delete-item --region "$REGION" --table-name "$APPROVALS_TABLE" \
      --key "{\"approval_id\":{\"S\":\"$approval_id\"}}" \
      >/dev/null
    deleted_approvals=$((deleted_approvals + 1))
  done

  # Delete the execution row itself.
  aws dynamodb delete-item --region "$REGION" --table-name "$EXEC_TABLE" \
    --key "{\"execution_id\":{\"S\":\"$exec_id\"}}" \
    >/dev/null

  echo "  ✓ $exec_id: tasks=$deleted_tasks approvals=$deleted_approvals"
}

case "${1:-}" in
  --help|-h|"")
    echo "Usage:"
    echo "  $0 <execution_id>           # Delete one execution and its tasks/approvals"
    echo "  $0 --all [--yes]            # Delete ALL executions (with confirmation unless --yes)"
    exit 0
    ;;

  --all)
    SKIP_PROMPT=false
    if [ "${2:-}" = "--yes" ]; then SKIP_PROMPT=true; fi

    echo "Listing all executions..."
    exec_ids=$(aws dynamodb scan --region "$REGION" --table-name "$EXEC_TABLE" \
      --projection-expression 'execution_id' \
      --query 'Items[].execution_id.S' --output text)

    if [ -z "$exec_ids" ]; then
      echo "No executions to delete."
      exit 0
    fi

    echo ""
    echo "The following executions will be deleted (along with their tasks and approvals):"
    for id in $exec_ids; do echo "  - $id"; done
    echo ""

    if [ "$SKIP_PROMPT" = false ]; then
      read -p "Proceed? [y/N] " confirm
      if [ "$confirm" != "y" ] && [ "$confirm" != "Y" ]; then
        echo "Aborted."
        exit 0
      fi
    fi

    for id in $exec_ids; do
      delete_execution "$id"
    done
    echo ""
    echo "Done."
    ;;

  *)
    delete_execution "$1"
    ;;
esac
