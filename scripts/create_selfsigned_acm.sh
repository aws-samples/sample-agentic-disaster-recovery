#!/usr/bin/env bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
#
# create_selfsigned_acm.sh — import a self-signed cert into ACM for TEST use.
#
# The control panel ALB terminates TLS and runs Cognito auth, which requires an
# ACM certificate. A trusted public certificate needs a domain you control plus
# DNS validation (a Route 53 hosted zone). For a burner/test deployment where you
# just want HTTPS to work, this imports a self-signed certificate into ACM and
# prints its ARN to use as `cp_certificate_arn`.
#
# !!  TEST / DEMO ONLY  !!
#   - Browsers will show a certificate-trust warning (expected for self-signed).
#   - Do NOT use for anything shared or production — use a real ACM certificate
#     issued for a domain you own (see the README "Networking & TLS" section).
#   - Access is still gated by Cognito auth and the cp_allowed_cidrs allow-list.
#
# Usage:
#   scripts/create_selfsigned_acm.sh --region eu-central-1 [--cn dr-control-panel.test] [--days 365]
#
# Requires: awscli v2, openssl.

set -euo pipefail

REGION="${AWS_REGION:-eu-central-1}"
CN="dr-control-panel.test"
DAYS=365

die() { echo "error: $*" >&2; exit 1; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --region) REGION="$2"; shift 2 ;;
    --cn)     CN="$2"; shift 2 ;;
    --days)   DAYS="$2"; shift 2 ;;
    -h|--help) grep '^#' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown argument: $1" ;;
  esac
done

command -v aws >/dev/null 2>&1 || die "awscli not found on PATH"
command -v openssl >/dev/null 2>&1 || die "openssl not found on PATH"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

echo "Generating a self-signed certificate (CN=${CN}, ${DAYS} days)..." >&2
cat > "$TMP/san.cnf" <<EOF
[req]
distinguished_name = dn
x509_extensions = v3
prompt = no
[dn]
CN = ${CN}
[v3]
subjectAltName = DNS:${CN}
basicConstraints = critical,CA:FALSE
keyUsage = critical,digitalSignature,keyEncipherment
extendedKeyUsage = serverAuth
EOF
openssl req -x509 -nodes -newkey rsa:2048 \
  -keyout "$TMP/key.pem" -out "$TMP/cert.pem" \
  -days "$DAYS" -config "$TMP/san.cnf" >/dev/null 2>&1

echo "Importing into ACM in ${REGION}..." >&2
CERT_ARN="$(aws acm import-certificate \
  --region "$REGION" \
  --certificate "fileb://$TMP/cert.pem" \
  --private-key "fileb://$TMP/key.pem" \
  --tags Key=purpose,Value=dr-control-panel-test Key=self_signed,Value=true \
  --query CertificateArn --output text)"

[[ -n "$CERT_ARN" ]] || die "ACM import failed"

echo >&2
echo "Imported self-signed certificate (TEST ONLY):" >&2
echo "  $CERT_ARN" >&2
echo >&2
echo "Set this in var.tfvars:" >&2
echo "  cp_certificate_arn = \"$CERT_ARN\"" >&2
echo >&2
echo "Browsers will warn on the self-signed cert — expected. Use a real ACM cert for production." >&2

# Print the bare ARN on stdout so it can be captured:  CERT=$(scripts/create_selfsigned_acm.sh ...)
echo "$CERT_ARN"
