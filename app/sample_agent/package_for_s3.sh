#!/bin/bash
# Usage:
#   ./package_for_s3.sh          # Quick update: swap .py files only
#   ./package_for_s3.sh --full   # Full rebuild: reinstall deps + .py files

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUILD_DIR="$SCRIPT_DIR/build"
ZIP_FILE="$SCRIPT_DIR/sample_agent.zip"

mkdir -p "$(dirname "$ZIP_FILE")"

if [ "${1:-}" = "--full" ] || [ ! -f "$ZIP_FILE" ]; then
    echo "Full rebuild..."
    rm -rf "$BUILD_DIR"
    mkdir -p "$BUILD_DIR"

    pip3 install -r "$SCRIPT_DIR/requirements.txt" -t "$BUILD_DIR" --upgrade --platform manylinux2014_aarch64 --only-binary=:all: --python-version 3.13 --implementation cp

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
