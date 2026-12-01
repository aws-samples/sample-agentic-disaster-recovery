# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

# Cognito user pool for the DR Control Panel.
#
# The ALB performs the OIDC authentication dance (authenticate-cognito action,
# see control_panel.tf) and injects a signed identity header into each request;
# the application verifies that header's signature. Login therefore uses the
# Cognito hosted UI — there are no passwords in the application.
#
# Self-registration is DISABLED (allow_admin_create_user_only = true): operators
# must be provisioned explicitly (see scripts/register_cognito_user.sh). This is
# a deliberate control for a tool that triggers destructive DR operations and
# satisfies the Palisade CognitoSelfRegistrationEnabled control.
#
# Only created when the control panel is deployed AND the listener is HTTPS —
# the ALB authenticate-cognito action requires HTTPS. HTTP mode is local/test
# only and is gated at the application layer instead (fail-closed).

locals {
  cp_cognito_enabled    = var.cp_enabled && var.cp_listener_protocol == "HTTPS"
  cp_cognito_domain     = var.cp_cognito_domain_prefix != "" ? var.cp_cognito_domain_prefix : "${var.project_name}-dr-cp"
  cp_base_url           = var.cp_base_url != "" ? var.cp_base_url : (var.cp_enabled ? "https://${aws_lb.control_panel[0].dns_name}" : "")
  cp_oauth_callback_url = "${local.cp_base_url}/oauth2/idpresponse"

  # Cognito hosted-UI logout endpoint (empty unless deployed with HTTPS). Built
  # with splat+join so it resolves to "" without indexing an empty list when the
  # Cognito resources are not created.
  cp_logout_url = local.cp_cognito_enabled ? format(
    "https://%s.auth.%s.amazoncognito.com/logout?client_id=%s&logout_uri=%s",
    join("", aws_cognito_user_pool_domain.cp[*].domain),
    var.target_region,
    join("", aws_cognito_user_pool_client.cp[*].id),
    urlencode(local.cp_base_url),
  ) : ""
}

resource "aws_cognito_user_pool" "cp" {
  count = local.cp_cognito_enabled ? 1 : 0

  name = "${var.project_name}-dr-control-panel"

  # No self sign-up: operators are created by an administrator only.
  admin_create_user_config {
    allow_admin_create_user_only = true
  }

  username_attributes      = ["email"]
  auto_verified_attributes = ["email"]

  password_policy {
    minimum_length                   = 12
    require_lowercase                = true
    require_uppercase                = true
    require_numbers                  = true
    require_symbols                  = true
    temporary_password_validity_days = 3
  }

  # Encourage MFA (operators of a destructive tool). OPTIONAL so first-login via
  # a temporary password is not blocked before a user enrols a factor; set to
  # "ON" once all operators have enrolled.
  # Threat protection (adaptive auth, compromised-credential checks). AUDIT logs
  # risk without blocking logins; switch to ENFORCED once operators have settled
  # in and you've reviewed the risk signals.
  user_pool_add_ons {
    advanced_security_mode = "AUDIT"
  }

  mfa_configuration = "OPTIONAL"
  software_token_mfa_configuration {
    enabled = true
  }

  account_recovery_setting {
    recovery_mechanism {
      name     = "verified_email"
      priority = 1
    }
  }
}

# Roles for the application's authorization model. The app reads the user's
# cognito:groups claim: "admin" bypasses the per-application approval_contacts
# check; "operator"/"viewer" are ordinary roles. Operators are added to a group
# by the registration script (scripts/register_cognito_user.sh).
resource "aws_cognito_user_group" "cp" {
  for_each = local.cp_cognito_enabled ? toset(["admin", "operator", "viewer"]) : toset([])

  name         = each.key
  user_pool_id = aws_cognito_user_pool.cp[0].id
  description  = "DR control panel ${each.key} role"
}

resource "aws_cognito_user_pool_domain" "cp" {
  count = local.cp_cognito_enabled ? 1 : 0

  domain       = local.cp_cognito_domain
  user_pool_id = aws_cognito_user_pool.cp[0].id
}

resource "aws_cognito_user_pool_client" "cp" {
  count = local.cp_cognito_enabled ? 1 : 0

  name         = "${var.project_name}-dr-control-panel-alb"
  user_pool_id = aws_cognito_user_pool.cp[0].id

  # The ALB authenticate-cognito action requires a confidential client
  # (client secret) using the authorization-code flow.
  generate_secret                      = true
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_flows_user_pool_client = true
  allowed_oauth_scopes                 = ["openid", "email", "profile"]
  supported_identity_providers         = ["COGNITO"]

  callback_urls = [local.cp_oauth_callback_url]
  logout_urls   = [local.cp_base_url]

  # Short-lived tokens; refresh handled by the ALB session.
  access_token_validity  = 60
  id_token_validity      = 60
  refresh_token_validity = 1
  token_validity_units {
    access_token  = "minutes"
    id_token      = "minutes"
    refresh_token = "days"
  }

  prevent_user_existence_errors = "ENABLED"
}

output "cp_cognito_user_pool_id" {
  description = "Cognito user pool ID for the control panel (empty unless deployed with HTTPS). Use with scripts/register_cognito_user.sh."
  value       = local.cp_cognito_enabled ? aws_cognito_user_pool.cp[0].id : ""
}

output "cp_cognito_hosted_ui_domain" {
  description = "Cognito hosted-UI domain for the control panel login (empty unless deployed with HTTPS)."
  value       = local.cp_cognito_enabled ? "https://${aws_cognito_user_pool_domain.cp[0].domain}.auth.${var.target_region}.amazoncognito.com" : ""
}
