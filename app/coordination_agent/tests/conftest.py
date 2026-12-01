# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Shared pytest configuration and fixtures for the coordinator agent tests.

Sets up the Python path so tests can import the package from the repo root
without needing to install it, and provides module-scoped fixtures for AWS
mocking (added in later steps).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Put the repo root on sys.path so `import app.coordination_agent...` works.
_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

# Mock AWS credentials so boto3 never talks to real AWS during tests.
os.environ.setdefault("AWS_ACCESS_KEY_ID", "testing")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "testing")
os.environ.setdefault("AWS_SESSION_TOKEN", "testing")
os.environ.setdefault("AWS_DEFAULT_REGION", "eu-central-1")
