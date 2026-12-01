#!/bin/bash

# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

# Package the coordination agent for AgentCore Runtime deployment.
#
# Usage:
#   ./package_for_s3.sh          # Quick update: swap .py files only
#   ./package_for_s3.sh --full   # Full rebuild: reinstall deps + .py files

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
BUILD_DIR="$SCRIPT_DIR/build"
ZIP_FILE="$REPO_ROOT/infra/resources/artifacts/agents/coordination_agent.zip"

mkdir -p "$(dirname "$ZIP_FILE")"

PY_FILES="agent.py local_tools.py utils.py mrdr_parser.py state.py payload.py s3_io.py registry.py"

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
    "$PY" -m pip install -r "$SCRIPT_DIR/requirements.txt" -t "$BUILD_DIR" \
        --upgrade \
        --platform manylinux2014_aarch64 \
        --only-binary=:all: \
        --python-version 3.13 \
        --implementation cp

    mkdir -p "$BUILD_DIR/app/coordination_agent"
    touch "$BUILD_DIR/app/__init__.py"

    for f in $PY_FILES; do
        cp "$SCRIPT_DIR/$f" "$BUILD_DIR/app/coordination_agent/"
    done

    cd "$BUILD_DIR"
    rm -f "$ZIP_FILE"
    zip -r "$ZIP_FILE" . \
        -x "*.pyc" \
        -x "*__pycache__*" \
        -x "*.DS_Store"
    cd "$SCRIPT_DIR"
    rm -rf "$BUILD_DIR"
else
    echo "Quick update (swapping .py files)..."
    TEMP_DIR=$(mktemp -d)
    mkdir -p "$TEMP_DIR/app/coordination_agent"
    for f in $PY_FILES; do
        cp "$SCRIPT_DIR/$f" "$TEMP_DIR/app/coordination_agent/"
    done
    cd "$TEMP_DIR"
    zip "$ZIP_FILE" app/coordination_agent/*.py
    cd "$SCRIPT_DIR"
    rm -rf "$TEMP_DIR"
fi

echo "Package: $ZIP_FILE"
echo "Size: $(du -h "$ZIP_FILE" | cut -f1)"
