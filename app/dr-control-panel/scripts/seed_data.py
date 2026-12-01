#!/usr/bin/env python3
"""Seed script for populating DynamoDB Local with sample DR Control Panel data.

Creates the required DynamoDB tables (if they don't exist) and inserts sample
application registry entries, executions, tasks, and approvals for local
development and demos.

Usage:
    python scripts/seed_data.py

Environment variables:
    DYNAMODB_ENDPOINT_URL: DynamoDB Local endpoint (default: http://localhost:8001)
    REGISTRY_TABLE_NAME: Application registry table name (default: dr-application-registry)
    EXECUTIONS_TABLE_NAME: Executions table name (default: dr-executions)
    TASKS_TABLE_NAME: Tasks table name (default: dr-tasks)
    APPROVALS_TABLE_NAME: Approvals table name (default: dr-approvals)
"""

import os
import uuid
from datetime import datetime, timezone, timedelta

import boto3
from botocore.exceptions import ClientError

# Configuration from environment or defaults
DYNAMODB_ENDPOINT_URL = os.environ.get("DYNAMODB_ENDPOINT_URL", "http://localhost:8001")
REGISTRY_TABLE_NAME = os.environ.get("REGISTRY_TABLE_NAME", "dr-application-registry")
EXECUTIONS_TABLE_NAME = os.environ.get("EXECUTIONS_TABLE_NAME", "dr-executions")
TASKS_TABLE_NAME = os.environ.get("TASKS_TABLE_NAME", "dr-tasks")
APPROVALS_TABLE_NAME = os.environ.get("APPROVALS_TABLE_NAME", "dr-approvals")
REGION = os.environ.get("AWS_DEFAULT_REGION", "eu-central-1")


def get_dynamodb_client():
    """Create a boto3 DynamoDB client pointing to DynamoDB Local."""
    return boto3.client(
        "dynamodb",
        endpoint_url=DYNAMODB_ENDPOINT_URL,
        region_name=REGION,
        aws_access_key_id="fakeAccessKeyId",
        aws_secret_access_key="fakeSecretAccessKey",
    )


def get_dynamodb_resource():
    """Create a boto3 DynamoDB resource pointing to DynamoDB Local."""
    return boto3.resource(
        "dynamodb",
        endpoint_url=DYNAMODB_ENDPOINT_URL,
        region_name=REGION,
        aws_access_key_id="fakeAccessKeyId",
        aws_secret_access_key="fakeSecretAccessKey",
    )


def create_registry_table(client):
    """Create the application registry table if it doesn't exist."""
    try:
        client.describe_table(TableName=REGISTRY_TABLE_NAME)
        print(f"  Table '{REGISTRY_TABLE_NAME}' already exists.")
    except ClientError as e:
        if e.response["Error"]["Code"] == "ResourceNotFoundException":
            client.create_table(
                TableName=REGISTRY_TABLE_NAME,
                KeySchema=[{"AttributeName": "app_id", "KeyType": "HASH"}],
                AttributeDefinitions=[{"AttributeName": "app_id", "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST",
            )
            print(f"  Created table '{REGISTRY_TABLE_NAME}'.")
        else:
            raise


def create_executions_table(client):
    """Create the dr_executions table with GSI."""
    try:
        client.describe_table(TableName=EXECUTIONS_TABLE_NAME)
        print(f"  Table '{EXECUTIONS_TABLE_NAME}' already exists.")
    except ClientError as e:
        if e.response["Error"]["Code"] == "ResourceNotFoundException":
            client.create_table(
                TableName=EXECUTIONS_TABLE_NAME,
                KeySchema=[{"AttributeName": "execution_id", "KeyType": "HASH"}],
                AttributeDefinitions=[
                    {"AttributeName": "execution_id", "AttributeType": "S"},
                    {"AttributeName": "status", "AttributeType": "S"},
                    {"AttributeName": "started_at", "AttributeType": "S"},
                ],
                GlobalSecondaryIndexes=[
                    {
                        "IndexName": "status-startedAt-index",
                        "KeySchema": [
                            {"AttributeName": "status", "KeyType": "HASH"},
                            {"AttributeName": "started_at", "KeyType": "RANGE"},
                        ],
                        "Projection": {"ProjectionType": "ALL"},
                    },
                ],
                BillingMode="PAY_PER_REQUEST",
            )
            print(f"  Created table '{EXECUTIONS_TABLE_NAME}'.")
        else:
            raise


def create_tasks_table(client):
    """Create the dr_tasks table."""
    try:
        client.describe_table(TableName=TASKS_TABLE_NAME)
        print(f"  Table '{TASKS_TABLE_NAME}' already exists.")
    except ClientError as e:
        if e.response["Error"]["Code"] == "ResourceNotFoundException":
            client.create_table(
                TableName=TASKS_TABLE_NAME,
                KeySchema=[
                    {"AttributeName": "execution_id", "KeyType": "HASH"},
                    {"AttributeName": "task_key", "KeyType": "RANGE"},
                ],
                AttributeDefinitions=[
                    {"AttributeName": "execution_id", "AttributeType": "S"},
                    {"AttributeName": "task_key", "AttributeType": "S"},
                ],
                BillingMode="PAY_PER_REQUEST",
            )
            print(f"  Created table '{TASKS_TABLE_NAME}'.")
        else:
            raise


def create_approvals_table(client):
    """Create the dr_approvals table with GSI."""
    try:
        client.describe_table(TableName=APPROVALS_TABLE_NAME)
        print(f"  Table '{APPROVALS_TABLE_NAME}' already exists.")
    except ClientError as e:
        if e.response["Error"]["Code"] == "ResourceNotFoundException":
            client.create_table(
                TableName=APPROVALS_TABLE_NAME,
                KeySchema=[{"AttributeName": "approval_id", "KeyType": "HASH"}],
                AttributeDefinitions=[
                    {"AttributeName": "approval_id", "AttributeType": "S"},
                    {"AttributeName": "execution_id", "AttributeType": "S"},
                    {"AttributeName": "status", "AttributeType": "S"},
                ],
                GlobalSecondaryIndexes=[
                    {
                        "IndexName": "executionId-status-index",
                        "KeySchema": [
                            {"AttributeName": "execution_id", "KeyType": "HASH"},
                            {"AttributeName": "status", "KeyType": "RANGE"},
                        ],
                        "Projection": {"ProjectionType": "ALL"},
                    },
                ],
                BillingMode="PAY_PER_REQUEST",
            )
            print(f"  Created table '{APPROVALS_TABLE_NAME}'.")
        else:
            raise


def seed_registry(dynamodb):
    """Seed sample application registry entries."""
    table = dynamodb.Table(REGISTRY_TABLE_NAME)

    apps = [
        {
            "app_id": "payments-app",
            "business_unit": "Finance",
            "tf_organization": "zurich-ccoe",
            "tf_workspace": "payments-app-prod",
            "primary_region": "eu-central-1",
            "dr_region": "eu-west-1",
            "rpo_hours": 24,
            "approval_contacts": ["owner@example.com", "backup-owner@example.com"],
            "last_failover": "2024-06-15T08:00:00Z",
            "current_state": "primary_active",
        },
        {
            "app_id": "identity-service",
            "business_unit": "Security",
            "tf_organization": "zurich-ccoe",
            "tf_workspace": "identity-service-prod",
            "primary_region": "eu-central-1",
            "dr_region": "eu-west-1",
            "rpo_hours": 4,
            "approval_contacts": ["iam-team@example.com", "security-lead@example.com"],
            "last_failover": "2025-01-10T14:30:00Z",
            "current_state": "dr_active",
        },
        {
            "app_id": "analytics-platform",
            "business_unit": "Data",
            "tf_organization": "zurich-ccoe",
            "tf_workspace": "analytics-platform-prod",
            "primary_region": "eu-central-1",
            "dr_region": "eu-west-1",
            "rpo_hours": 48,
            "approval_contacts": ["data-team@example.com", "owner@example.com"],
            "current_state": "primary_active",
        },
        {
            "app_id": "customer-portal",
            "business_unit": "Customer Experience",
            "sub_app": "portal-web",
            "tf_organization": "zurich-ccoe",
            "tf_workspace": "customer-portal-prod",
            "primary_region": "eu-central-1",
            "dr_region": "eu-west-1",
            "rpo_hours": 12,
            "approval_contacts": ["portal-team@example.com", "ops-lead@example.com"],
            "last_failover": "2025-01-15T10:00:00Z",
            "current_state": "failover_in_progress",
        },
    ]

    for app in apps:
        table.put_item(Item=app)
        print(f"  Seeded registry entry: {app['app_id']} (state: {app['current_state']})")


def seed_executions_and_tasks(dynamodb):
    """Seed sample executions and tasks."""
    exec_table = dynamodb.Table(EXECUTIONS_TABLE_NAME)
    tasks_table = dynamodb.Table(TASKS_TABLE_NAME)
    approvals_table = dynamodb.Table(APPROVALS_TABLE_NAME)

    now = datetime.now(timezone.utc)

    # --- Execution 1: Completed DR event for payments-app ---
    exec1_id = "exec-payments-20240615"
    exec_table.put_item(Item={
        "execution_id": exec1_id,
        "app_id": "payments-app",
        "scenario": "dr_event",
        "status": "done",
        "started_at": "2024-06-15T08:00:00.000Z",
        "ended_at": "2024-06-15T09:45:00.000Z",
        "app_registry_snapshot": {
            "app_id": "payments-app",
            "business_unit": "Finance",
            "dr_region": "eu-west-1",
            "primary_region": "eu-central-1",
            "triggered_by": "owner@example.com",
        },
    })

    tasks1 = [
        {"task_key": "Pre-requisite#0001", "stage": "Pre-requisite", "sno": 1, "work_item_raw": "Verify RDS replica lag", "routed_to": "readiness_agent", "status": "done", "started_at": "2024-06-15T08:00:30.000Z", "ended_at": "2024-06-15T08:05:00.000Z"},
        {"task_key": "Pre-requisite#0002", "stage": "Pre-requisite", "sno": 2, "work_item_raw": "Verify S3 replication status", "routed_to": "readiness_agent", "status": "done", "started_at": "2024-06-15T08:05:30.000Z", "ended_at": "2024-06-15T08:08:00.000Z"},
        {"task_key": "MRDR#0001", "stage": "MRDR", "sno": 1, "work_item_raw": "Stop primary EC2 instances", "routed_to": "infra_agent", "status": "done", "started_at": "2024-06-15T08:10:00.000Z", "ended_at": "2024-06-15T08:15:00.000Z"},
        {"task_key": "MRDR#0002", "stage": "MRDR", "sno": 2, "work_item_raw": "Create on-demand RDS snapshot", "routed_to": "infra_agent", "status": "done", "started_at": "2024-06-15T08:15:30.000Z", "ended_at": "2024-06-15T08:25:00.000Z"},
        {"task_key": "MRDR#0003", "stage": "MRDR", "sno": 3, "work_item_raw": "Apply Terraform DR configuration", "routed_to": "infra_agent", "status": "done", "started_at": "2024-06-15T08:30:00.000Z", "ended_at": "2024-06-15T09:10:00.000Z"},
        {"task_key": "MRDR#0004", "stage": "MRDR", "sno": 4, "work_item_raw": "Update Route53 DNS records", "routed_to": "infra_agent", "status": "done", "started_at": "2024-06-15T09:10:30.000Z", "ended_at": "2024-06-15T09:20:00.000Z"},
        {"task_key": "MRDR#0005", "stage": "MRDR", "sno": 5, "work_item_raw": "Validate DR deployment health", "routed_to": "validation_agent", "status": "done", "started_at": "2024-06-15T09:20:30.000Z", "ended_at": "2024-06-15T09:40:00.000Z", "result": {"status": "PASS", "checks_passed": 4, "checks_total": 4}},
    ]

    for task in tasks1:
        task["execution_id"] = exec1_id
        tasks_table.put_item(Item=task)

    print(f"  Seeded execution: {exec1_id} (done, {len(tasks1)} tasks)")

    # --- Execution 2: In-progress with pending approval for customer-portal ---
    exec2_id = "exec-portal-20250115"
    exec_table.put_item(Item={
        "execution_id": exec2_id,
        "app_id": "customer-portal",
        "scenario": "dr_event",
        "status": "awaiting_approval",
        "started_at": (now - timedelta(minutes=12)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
        "app_registry_snapshot": {
            "app_id": "customer-portal",
            "business_unit": "Customer Experience",
            "sub_app": "portal-web",
            "dr_region": "eu-west-1",
            "primary_region": "eu-central-1",
            "triggered_by": "portal-team@example.com",
        },
    })

    approval_id = str(uuid.uuid4())
    tasks2 = [
        {"task_key": "Pre-requisite#0001", "stage": "Pre-requisite", "sno": 1, "work_item_raw": "Verify RDS replica lag", "routed_to": "readiness_agent", "status": "done", "started_at": (now - timedelta(minutes=11)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z", "ended_at": (now - timedelta(minutes=9)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"},
        {"task_key": "Pre-requisite#0002", "stage": "Pre-requisite", "sno": 2, "work_item_raw": "Verify ElastiCache sync", "routed_to": "readiness_agent", "status": "done", "started_at": (now - timedelta(minutes=9)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z", "ended_at": (now - timedelta(minutes=7)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"},
        {"task_key": "MRDR#0001", "stage": "MRDR", "sno": 1, "work_item_raw": "Stop primary EC2 instances", "routed_to": "approval_hook", "status": "awaiting_approval", "started_at": (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z", "approval_id": approval_id},
        {"task_key": "MRDR#0002", "stage": "MRDR", "sno": 2, "work_item_raw": "Apply Terraform DR config", "routed_to": "infra_agent", "status": "not_started"},
        {"task_key": "MRDR#0003", "stage": "MRDR", "sno": 3, "work_item_raw": "Update DNS records", "routed_to": "infra_agent", "status": "not_started"},
        {"task_key": "MRDR#0004", "stage": "MRDR", "sno": 4, "work_item_raw": "Validate deployment", "routed_to": "validation_agent", "status": "not_started"},
    ]

    for task in tasks2:
        task["execution_id"] = exec2_id
        tasks_table.put_item(Item=task)

    # Seed the pending approval
    approvals_table.put_item(Item={
        "approval_id": approval_id,
        "execution_id": exec2_id,
        "workflow_id": exec2_id,
        "task_key": "MRDR#0001",
        "action_type": "destructive_action",
        "action_description": "Stop 3 primary EC2 instances (i-0portal111aaa, i-0portal222bbb, i-0portal333ccc) in eu-central-1",
        "resource_details": '{"instances": ["i-0portal111aaa", "i-0portal222bbb", "i-0portal333ccc"], "region": "eu-central-1"}',
        "approvers": ["portal-team@example.com", "ops-lead@example.com"],
        "status": "PENDING",
        "requested_at": (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
        "requested_by": "coordinator",
    })

    print(f"  Seeded execution: {exec2_id} (awaiting_approval, {len(tasks2)} tasks, 1 pending approval)")

    # --- Execution 3: Failed for analytics-platform ---
    exec3_id = "exec-analytics-20250110"
    exec_table.put_item(Item={
        "execution_id": exec3_id,
        "app_id": "analytics-platform",
        "scenario": "annual_test",
        "status": "failed",
        "started_at": "2025-01-10T06:00:00.000Z",
        "ended_at": "2025-01-10T06:22:00.000Z",
        "app_registry_snapshot": {
            "app_id": "analytics-platform",
            "business_unit": "Data",
            "dr_region": "eu-west-1",
            "primary_region": "eu-central-1",
            "triggered_by": "data-team@example.com",
        },
    })

    tasks3 = [
        {"task_key": "Pre-requisite#0001", "stage": "Pre-requisite", "sno": 1, "work_item_raw": "Verify Redshift snapshot", "routed_to": "readiness_agent", "status": "done", "started_at": "2025-01-10T06:00:30.000Z", "ended_at": "2025-01-10T06:08:00.000Z"},
        {"task_key": "MRDR#0001", "stage": "MRDR", "sno": 1, "work_item_raw": "Create on-demand RDS snapshot", "routed_to": "infra_agent", "status": "failed", "started_at": "2025-01-10T06:14:30.000Z", "ended_at": "2025-01-10T06:22:00.000Z", "error": {"message": "RDS snapshot creation timed out after 450 seconds", "code": "TIMEOUT"}},
        {"task_key": "MRDR#0002", "stage": "MRDR", "sno": 2, "work_item_raw": "Apply Terraform DR config", "routed_to": "infra_agent", "status": "skipped"},
        {"task_key": "MRDR#0003", "stage": "MRDR", "sno": 3, "work_item_raw": "Validate deployment", "routed_to": "validation_agent", "status": "skipped"},
    ]

    for task in tasks3:
        task["execution_id"] = exec3_id
        tasks_table.put_item(Item=task)

    print(f"  Seeded execution: {exec3_id} (failed, {len(tasks3)} tasks)")


def main():
    """Create tables and seed sample data into DynamoDB Local."""
    print(f"DynamoDB endpoint:   {DYNAMODB_ENDPOINT_URL}")
    print(f"Registry table:      {REGISTRY_TABLE_NAME}")
    print(f"Executions table:    {EXECUTIONS_TABLE_NAME}")
    print(f"Tasks table:         {TASKS_TABLE_NAME}")
    print(f"Approvals table:     {APPROVALS_TABLE_NAME}")
    print()

    client = get_dynamodb_client()
    dynamodb = get_dynamodb_resource()

    print("Creating tables...")
    create_registry_table(client)
    create_executions_table(client)
    create_tasks_table(client)
    create_approvals_table(client)
    print()

    print("Seeding application registry...")
    seed_registry(dynamodb)
    print()

    print("Seeding executions, tasks, and approvals...")
    seed_executions_and_tasks(dynamodb)
    print()

    print("Done! Seed data loaded successfully.")


if __name__ == "__main__":
    main()
