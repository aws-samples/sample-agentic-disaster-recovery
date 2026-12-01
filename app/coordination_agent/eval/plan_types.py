# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Shared vocabulary for the eval: scenario keys, columns, and routing targets."""

from __future__ import annotations

from typing import Literal, get_args

# Scenario keys the coordinator understands (payload.Scenario), mapped to the
# spreadsheet column headers the MRDR parser reads.
SCENARIO_KEYS: tuple[str, ...] = ("migration", "initial_test", "annual_test", "dr_event")

SCENARIO_TO_COLUMN: dict[str, str] = {
    "migration": "Migration",
    "initial_test": "Initial MRDR Test",
    "annual_test": "Annual DR Test",
    "dr_event": "DR Event",
}

# Valid routing targets in ground truth. "approval_gate" is not a sub-agent tool —
# it marks a step the coordinator should escalate via request_approval.
ExpectedAgent = Literal[
    "readiness_agent",
    "infra_agent",
    "code_agent",
    "validation_agent",
    "approval_gate",
]

VALID_AGENTS: frozenset[str] = frozenset(get_args(ExpectedAgent))


def validate_agent(value: object, where: str) -> ExpectedAgent:
    """Return ``value`` if it's a valid routing target, else raise ``ValueError``.

    ``where`` is a human-readable location (e.g. ``"case:task_key"``) folded into
    the error so a bad label points at its source.
    """
    if value not in VALID_AGENTS:
        raise ValueError(
            f"{where}: {value!r} is not a valid routing target; "
            f"expected one of {sorted(VALID_AGENTS)}"
        )
    return value  # type: ignore[return-value]


__all__ = [
    "ExpectedAgent",
    "SCENARIO_KEYS",
    "SCENARIO_TO_COLUMN",
    "VALID_AGENTS",
    "validate_agent",
]
