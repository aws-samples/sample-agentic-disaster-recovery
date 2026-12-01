# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

output "arn" {
  value       = aws_lambda_function.function.arn
  description = "ARN of the lambda function"
}

output "invocation_arn" {
  value       = aws_lambda_function.function.invoke_arn
  description = "Invocation ARN of the lambda function"
}

