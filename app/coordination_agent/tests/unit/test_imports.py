# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""S01 acceptance test 1: package imports cleanly."""

from __future__ import annotations


def test_top_level_import() -> None:
    """Package root imports without error and exposes ``__version__``."""
    from app import coordination_agent  # noqa: PLC0415

    assert hasattr(coordination_agent, "__version__")
    assert isinstance(coordination_agent.__version__, str)


def test_payload_module_imports() -> None:
    """Payload module imports with discriminated union available."""
    from app.coordination_agent import payload  # noqa: PLC0415

    assert payload.CoordinatorPayload is not None
    assert payload.StartDrInput is not None
    assert payload.ContinueDrInput is not None
