# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Load the hand-authored eval corpus (realistic ``plan.xlsx`` + ``ground_truth.yaml``).

This is the eval's input layer. Unlike the previous generator-based approach, the
workbook and its ground truth come from **separate** artefacts authored by hand:

- ``<case>/plan.xlsx`` — a realistic, deliberately-messy MRDR workbook (the exact
  bytes the coordinator ingests, parsed by the *production* parser).
- ``<case>/ground_truth.yaml`` — an independent human judgement of which sub-agent
  each step should route to, keyed by the task key the production parser emits.

Because ground truth is not derived from the workbook, a high eval score reflects
the coordinator agreeing with a human's routing call on a real-shaped plan — not
a generator and its labels agreeing with each other.

Loading is strict: every ground-truth ``task_key`` must exist among the parsed
tasks, and every step must be in scope (flagged ``Y``) for at least one scenario
it declares routing for. Mismatches raise :class:`CorpusError` so a fixture that
drifts from its labels fails loudly rather than silently under-scoring.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from app.coordination_agent.eval.plan_types import (
    SCENARIO_KEYS,
    SCENARIO_TO_COLUMN,
    ExpectedAgent,
    validate_agent,
)
from app.coordination_agent.mrdr_parser import parse_mrdr_xlsx_bytes

_CORPUS_ROOT = Path(__file__).resolve().parent / "corpus"


class CorpusError(ValueError):
    """A corpus fixture is malformed or inconsistent with its ground truth."""


def _check_agent(value: object, where: str) -> ExpectedAgent:
    """``validate_agent`` but surfacing a :class:`CorpusError` on a bad label."""
    try:
        return validate_agent(value, where=where)
    except ValueError as exc:
        raise CorpusError(str(exc)) from exc


@dataclass(frozen=True)
class CorpusStep:
    """One ground-truth routing label, resolved against the parsed workbook."""

    task_key: str
    # routing per scenario key; a scenario absent here means "not labelled for it".
    routing_by_scenario: dict[str, ExpectedAgent]
    # scenario keys the parsed row is actually flagged Y for.
    in_scope_scenarios: frozenset[str]


@dataclass(frozen=True)
class CorpusCase:
    """A loaded eval case: the plan bytes plus its resolved ground truth."""

    name: str
    description: str
    plan_path: Path
    plan_bytes: bytes
    steps: list[CorpusStep]

    def scenarios(self) -> list[str]:
        """Scenario keys this case has at least one labelled, in-scope step for."""
        out: set[str] = set()
        for step in self.steps:
            for scenario in step.routing_by_scenario:
                if scenario in step.in_scope_scenarios:
                    out.add(scenario)
        return sorted(out)

    def ground_truth(self, scenario: str) -> list[dict[str, str]]:
        """Ordered ``[{task_key, expected_agent}]`` for ``scenario``.

        Ordered by the canonical (stage, sno) implied by the task key, matching
        the order the coordinator receives the formatted task list. Only steps
        that are in scope *and* labelled for ``scenario`` are included.
        """
        rows: list[tuple[tuple[int, int], dict[str, str]]] = []
        for step in self.steps:
            if scenario not in step.in_scope_scenarios:
                continue
            agent = step.routing_by_scenario.get(scenario)
            if agent is None:
                continue
            rows.append((_task_sort_key(step.task_key),
                         {"task_key": step.task_key, "expected_agent": agent}))
        rows.sort(key=lambda pair: pair[0])
        return [row for _, row in rows]


_STAGE_ORDER = {"pre-requisite": 0, "mrdr": 1, "mrdr-failback": 2}


def _task_sort_key(task_key: str) -> tuple[int, int]:
    """Sort key from a ``{stage}#{sno:04d}`` task key."""
    stage, _, sno = task_key.rpartition("#")
    return (_STAGE_ORDER.get(stage.strip().lower(), 9), int(sno))


def load_case(case_dir: Path) -> CorpusCase:
    """Load and validate one corpus case directory."""
    plan_path = case_dir / "plan.xlsx"
    gt_path = case_dir / "ground_truth.yaml"
    if not plan_path.exists():
        raise CorpusError(f"{case_dir.name}: missing plan.xlsx")
    if not gt_path.exists():
        raise CorpusError(f"{case_dir.name}: missing ground_truth.yaml")

    plan_bytes = plan_path.read_bytes()
    plan = parse_mrdr_xlsx_bytes(plan_bytes)  # production parser — same as ingest

    # Map parsed task key → the scenario keys it's flagged Y for.
    scope: dict[str, frozenset[str]] = {}
    for task in plan.tasks:
        key = f"{task.stage}#{task.sno:04d}"
        flagged = frozenset(
            scenario for scenario in SCENARIO_KEYS
            if task.scenario_flags.get(SCENARIO_TO_COLUMN[scenario])
        )
        scope[key] = flagged

    doc = yaml.safe_load(gt_path.read_text()) or {}
    name = doc.get("name") or case_dir.name
    description = doc.get("description", "")
    raw_steps = doc.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise CorpusError(f"{case_dir.name}: ground_truth.yaml has no 'steps' list")

    steps: list[CorpusStep] = []
    for entry in raw_steps:
        task_key = entry.get("task_key")
        if not task_key:
            raise CorpusError(f"{case_dir.name}: a step is missing 'task_key'")
        if task_key not in scope:
            raise CorpusError(
                f"{case_dir.name}: ground-truth task_key {task_key!r} is not in the "
                f"parsed plan. Parsed keys: {sorted(scope)}"
            )
        routing_by_scenario = _resolve_routing(case_dir.name, task_key, entry.get("routing"),
                                                scope[task_key])
        steps.append(CorpusStep(task_key=task_key,
                                routing_by_scenario=routing_by_scenario,
                                in_scope_scenarios=scope[task_key]))

    return CorpusCase(name=name, description=description, plan_path=plan_path,
                      plan_bytes=plan_bytes, steps=steps)


def _resolve_routing(
    case: str, task_key: str, routing: Any, in_scope: frozenset[str]
) -> dict[str, ExpectedAgent]:
    """Normalise a step's ``routing`` (scalar or per-scenario map) to a dict.

    A scalar applies to every scenario the row is in scope for. A mapping is
    keyed by scenario key. Every labelled scenario must actually be in scope,
    otherwise the label can never be scored and is almost certainly a mistake.
    """
    if routing is None:
        raise CorpusError(f"{case}: step {task_key!r} has no 'routing'")

    if isinstance(routing, str):
        agent = _check_agent(routing, where=f"{case}:{task_key}")
        if not in_scope:
            raise CorpusError(
                f"{case}: step {task_key!r} is labelled but out of scope for every "
                f"scenario (no scenario flag is Y)"
            )
        return {scenario: agent for scenario in in_scope}

    if isinstance(routing, dict):
        resolved: dict[str, ExpectedAgent] = {}
        for scenario, value in routing.items():
            if scenario not in SCENARIO_KEYS:
                raise CorpusError(
                    f"{case}: step {task_key!r} routing has unknown scenario "
                    f"{scenario!r}; expected one of {list(SCENARIO_KEYS)}"
                )
            if scenario not in in_scope:
                raise CorpusError(
                    f"{case}: step {task_key!r} labels scenario {scenario!r} but the "
                    f"row's flag for it is not Y (in scope: {sorted(in_scope)})"
                )
            resolved[scenario] = _check_agent(value, where=f"{case}:{task_key}:{scenario}")
        if not resolved:
            raise CorpusError(f"{case}: step {task_key!r} routing map is empty")
        return resolved

    raise CorpusError(
        f"{case}: step {task_key!r} routing must be an agent name or a "
        f"scenario→agent map; got {type(routing).__name__}"
    )


def load_corpus(root: Path | None = None) -> list[CorpusCase]:
    """Load every case under the corpus root (dirs not starting with ``_``)."""
    base = root or _CORPUS_ROOT
    cases = [
        load_case(d)
        for d in sorted(base.iterdir())
        if d.is_dir() and not d.name.startswith("_")
    ]
    if not cases:
        raise CorpusError(f"no corpus cases found under {base}")
    return cases


def cases_by_name(root: Path | None = None) -> dict[str, CorpusCase]:
    """Index of loaded cases by name."""
    return {c.name: c for c in load_corpus(root)}


__all__ = [
    "CorpusCase",
    "CorpusError",
    "CorpusStep",
    "cases_by_name",
    "load_case",
    "load_corpus",
]
