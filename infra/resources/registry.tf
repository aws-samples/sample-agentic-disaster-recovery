# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

# Application Registry
#
# Maps a UI-selected application to its Git and Infrastructure-as-Code config,
# regions, RPO and approval contacts. Read by the Control Panel UI (scan for the
# app dropdown, get_item by app_id) and read by the coordinator at DR-trigger
# time to enrich the start_dr payload (the UI sends only app_id).
#
# Named literally "dr-application-registry" to match REGISTRY_TABLE_NAME in the
# UI config and the IAM resource in control_panel.tf. Partition key is app_id.
# Inherits on-demand billing, PITR and KMS encryption from the dynamodb module.

module "app_registry" {
  source     = "../modules/dynamodb"
  table_name = "dr-application-registry"
  hash_key   = "app_id"

  stream_enabled = false
}

output "app_registry_table_name" {
  value       = "dr-application-registry"
  description = "Name of the Application Registry DynamoDB table."
}
