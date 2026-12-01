# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

terraform {
  required_version = "~> 1.0"
  # Partial backend. `deploy.sh` creates the state bucket
  # (agentic-dr-tf-state-<account_id>) and supplies bucket/key/region via
  # `terraform init -backend-config=...`. For manual init, pass the same flags.
  backend "s3" {}

  required_providers {
    aws = {
      version = ">=6.18"
    }
    null = {
      source  = "hashicorp/null"
      version = ">=3.0"
    }
  }
}
