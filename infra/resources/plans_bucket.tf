# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

# Plans & outputs S3 bucket.
#
# Holds the coordinator's input MRDR xlsx plans (``inputs/`` prefix) and the
# populated output logs produced at the end of each stage (``outputs/`` prefix).
#
# The base bucket comes from the reusable ``infra/modules/s3_bucket`` module
# (versioning, SSE, public-access-block, HTTPS-only policy). Lifecycle rules are
# layered on top as a separate ``aws_s3_bucket_lifecycle_configuration`` so the
# reusable module stays untouched.

module "plans_bucket" {
  source      = "../modules/s3_bucket"
  name_prefix = "${var.project_name}-dr-plans-"
}

resource "aws_s3_bucket_lifecycle_configuration" "plans_lifecycle" {
  bucket = module.plans_bucket.id

  # Inputs (MRDR plans supplied by the operator) — expire after 365 days.
  rule {
    id     = "expire-inputs-365d"
    status = "Enabled"

    filter {
      prefix = "inputs/"
    }

    expiration {
      days = 365
    }
  }

  # Outputs (populated logs produced per execution stage) — transition to
  # Glacier at 90 days, permanently expire at 2555 days (~7 years) to
  # satisfy the audit-retention requirement.
  rule {
    id     = "archive-outputs-90d-expire-2555d"
    status = "Enabled"

    filter {
      prefix = "outputs/"
    }

    transition {
      days          = 90
      storage_class = "GLACIER"
    }

    expiration {
      days = 2555
    }
  }

  # Noncurrent versions expire at 90 days (versioning is enabled by the module).
  rule {
    id     = "expire-noncurrent-versions-90d"
    status = "Enabled"

    filter {}

    noncurrent_version_expiration {
      noncurrent_days = 90
    }
  }

  # Abort incomplete multipart uploads after 7 days.
  rule {
    id     = "abort-incomplete-multipart-7d"
    status = "Enabled"

    filter {}

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }
}

# Explicit tags. The reusable ``s3_bucket`` module does not currently accept
# per-bucket tags, so tagging is deferred to a small extension of the module or
# a provider-level ``default_tags`` block. Until then this bucket inherits
# whatever the provider has configured (see ``provider.tf``).
#
# TODO: When the ``s3_bucket`` module gains a ``tags`` input (or we add
#       provider default tags), remove this comment and wire:
#       Project   = var.project_name
#       Component = "coordination-agent-plans"

output "plans_bucket_name" {
  value       = module.plans_bucket.name
  description = "Name of the DR plans + outputs S3 bucket."
}

output "plans_bucket_arn" {
  value       = module.plans_bucket.arn
  description = "ARN of the DR plans + outputs S3 bucket."
}
