#!/bin/bash
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

# Usage:
#   ./package_for_s3.sh          # Quick update: swap .py files only
#   ./package_for_s3.sh --full   # Full rebuild: reinstall deps + .py files

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUILD_DIR="$SCRIPT_DIR/build"
ZIP_FILE="$SCRIPT_DIR/../../infra/resources/artifacts/agents/readiness_agent.zip"

mkdir -p "$(dirname "$ZIP_FILE")"

if [ "${1:-}" = "--full" ] || [ ! -f "$ZIP_FILE" ]; then
    echo "Full rebuild..."
    rm -rf "$BUILD_DIR"
    mkdir -p "$BUILD_DIR"

    PY="${PYTHON_BIN:-}"
    if [ -z "$PY" ]; then
        for c in python3.13 python3.12 python3.11 python3.10 python3; do
            if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info[:2] >= (3,10) else 1)' 2>/dev/null; then PY="$c"; break; fi
        done
    fi
    [ -n "$PY" ] || { echo "ERROR: need Python >=3.10 on PATH (or set PYTHON_BIN)"; exit 1; }
    "$PY" -m pip install -r "$SCRIPT_DIR/requirements.txt" -t "$BUILD_DIR" --upgrade --platform manylinux2014_aarch64 --only-binary=:all: --python-version 3.13 --implementation cp

    cp "$SCRIPT_DIR"/*.py "$BUILD_DIR/"
    cp -r "$SCRIPT_DIR/utils" "$BUILD_DIR/"

    cd "$BUILD_DIR"
    rm -f "$ZIP_FILE"
    zip -r "$ZIP_FILE" . -x "*.pyc" -x "*__pycache__*" -x "*.DS_Store"
    cd "$SCRIPT_DIR"
    rm -rf "$BUILD_DIR"
else
    echo "Quick update (swapping .py files)..."
    cd "$SCRIPT_DIR"
    zip -u "$ZIP_FILE" *.py utils/streamable_http_sigv4.py
fi

echo "Package: $ZIP_FILE"
echo "Size: $(du -h "$ZIP_FILE" | cut -f1)"
