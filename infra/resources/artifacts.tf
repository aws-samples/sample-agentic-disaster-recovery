# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

module "artifacts_bucket" {
  source      = "../modules/s3_bucket"
  name_prefix = "${var.project_name}-code-artifacts-"
}

resource "aws_s3_object" "readiness_agent" {
    bucket = module.artifacts_bucket.name
    key    = "readiness_agent.zip"
    source = "${path.module}/artifacts/agents/readiness_agent.zip"
    etag   = filemd5("${path.module}/artifacts/agents/readiness_agent.zip")
}

resource "aws_s3_object" "infra_agent" {
    bucket = module.artifacts_bucket.name
    key    = "infra_agent.zip"
    source = "${path.module}/artifacts/agents/infra_agent.zip"
    etag   = filemd5("${path.module}/artifacts/agents/infra_agent.zip")
}

resource "aws_s3_object" "code_agent" {
    bucket = module.artifacts_bucket.name
    key    = "code_agent.zip"
    source = "${path.module}/artifacts/agents/code_agent.zip"
    etag   = filemd5("${path.module}/artifacts/agents/code_agent.zip")
}
