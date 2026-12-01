# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

provider "aws" {
  region = var.target_region
  default_tags {
    tags = {
      project = var.project_name
    }
  }
}

provider "aws" {
  alias  = "us_east"
  region = "us-east-1"
  default_tags {
    tags = {
      project = var.project_name
    }
  }
}
