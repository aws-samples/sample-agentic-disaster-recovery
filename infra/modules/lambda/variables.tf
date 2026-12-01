# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

variable "function_name" {
  type        = string
  description = "Name of the lambda function"
}

variable "handler_name" {
  type        = string
  description = "Name of the function handler"
}

variable "description" {
  type        = string
  description = "Description of the function"
}

variable "resource_policy" {
  type        = string
  description = "Lambda role IAM policy document"
}

variable "runtime" {
  type        = string
  default     = "python3.13"
  description = "Lambda runtime e.g. dotnet, python3.13 etc"
}

variable "code_archive" {
  type        = string
  default     = null
  description = "Zip file with lambda's code package"
}

variable "environment_variables" {
  type        = map(any)
  description = "Optional map of environment variables"
  default     = { DUMMY = "" }
}

variable "memory_size" {
  default     = 512
  description = "Memory size for the function"
  type        = number
}

variable "subnet_ids" {
  type        = list(string)
  default     = []
  description = "List of subnet id(s) to which lambda should be attached"
}

variable "security_group_ids" {
  type        = list(string)
  default     = []
  description = "List of security group id(s) to which lambda should be attached"
}

variable "source_code_hash" {
  type        = string
  default     = null
  description = "Base64-encoded SHA256 hash of the code archive, used to trigger updates on code changes"
}

variable "timeout" {
  type        = number
  default     = 15
  description = "Timeout in seconds for the Lambda function"
}
