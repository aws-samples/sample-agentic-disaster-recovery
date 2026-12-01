# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The committed corpus must parse through the production parser and its
hand-authored ground truth must line up with what the parser emits.

These guard the corpus (real ``.xlsx`` fixtures + independent ``ground_truth.yaml``)
against drift: a renamed step, a flag flipped, or a mislabelled scenario fails
here rather than silently mis-scoring a live run.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.coordination_agent.eval.corpus_loader import (
    CorpusError,
    load_case,
    load_corpus,
)
from app.coordination_agent.eval.plan_types import SCENARIO_KEYS, SCENARIO_TO_COLUMN
from app.coordination_agent.mrdr_parser import parse_mrdr_xlsx_bytes


def test_corpus_loads_and_is_nonempty() -> None:
    cases = load_corpus()
    assert len(cases) >= 5
    names = {c.name for c in cases}
    assert "canonical_failover" in names
    assert "ambiguous_routing" in names


def test_every_plan_parses_through_production_parser() -> None:
    for case in load_corpus():
        plan = parse_mrdr_xlsx_bytes(case.plan_bytes)
        assert plan.tasks, case.name
        # Every scenario flag parsed to a bool for all four columns.
        for task in plan.tasks:
            for column in SCENARIO_TO_COLUMN.values():
                assert isinstance(task.scenario_flags.get(column), bool), f"{case.name} {column}"


def test_ground_truth_keys_exist_in_parsed_plan() -> None:
    for case in load_corpus():
        plan = parse_mrdr_xlsx_bytes(case.plan_bytes)
        parsed_keys = {f"{t.stage}#{t.sno:04d}" for t in plan.tasks}
        for step in case.steps:
            assert step.task_key in parsed_keys, f"{case.name}: {step.task_key}"


def test_ground_truth_scope_matches_scenario_filter() -> None:
    """Ground-truth entries for a scenario == the parser+filter selection that are labelled."""
    for case in load_corpus():
        plan = parse_mrdr_xlsx_bytes(case.plan_bytes)
        labelled = {s.task_key for s in case.steps}
        for scenario in SCENARIO_KEYS:
            column = SCENARIO_TO_COLUMN[scenario]
            filtered = {
                f"{t.stage}#{t.sno:04d}" for t in plan.tasks if t.scenario_flags.get(column)
            }
            gt_keys = {e["task_key"] for e in case.ground_truth(scenario)}
            # Every ground-truth key for this scenario is in the filtered set...
            assert gt_keys <= filtered, f"{case.name}/{scenario}"
            # ...and every filtered+labelled key is in the ground truth (no silent drops).
            assert gt_keys == (filtered & labelled), f"{case.name}/{scenario}"


def test_ground_truth_ordered_by_stage_then_sno() -> None:
    for case in load_corpus():
        for scenario in case.scenarios():
            gt = case.ground_truth(scenario)
            keys = [e["task_key"] for e in gt]
            assert keys == sorted(keys, key=_order), f"{case.name}/{scenario}"


def _order(task_key: str) -> tuple[int, int]:
    stage, _, sno = task_key.rpartition("#")
    stage_order = {"pre-requisite": 0, "mrdr": 1, "mrdr-failback": 2}
    return (stage_order.get(stage.strip().lower(), 9), int(sno))


# -- Loader validation: malformed fixtures must fail loudly ------------------------------


def _write_case(tmp_path: Path, plan_bytes: bytes, yaml_text: str) -> Path:
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    (case_dir / "plan.xlsx").write_bytes(plan_bytes)
    (case_dir / "ground_truth.yaml").write_text(yaml_text)
    return case_dir


def _canonical_bytes() -> bytes:
    return next(c for c in load_corpus() if c.name == "canonical_failover").plan_bytes


def test_unknown_task_key_raises(tmp_path: Path) -> None:
    case_dir = _write_case(
        tmp_path, _canonical_bytes(),
        "name: bad\nsteps:\n  - task_key: 'MRDR#9999'\n    routing: code_agent\n",
    )
    with pytest.raises(CorpusError, match="not in the parsed plan"):
        load_case(case_dir)


def test_invalid_agent_raises(tmp_path: Path) -> None:
    case_dir = _write_case(
        tmp_path, _canonical_bytes(),
        "name: bad\nsteps:\n  - task_key: 'MRDR#0001'\n    routing: wizard_agent\n",
    )
    with pytest.raises(CorpusError, match="not a valid routing target"):
        load_case(case_dir)


def test_out_of_scope_scenario_label_raises(tmp_path: Path) -> None:
    # MRDR#0001 is DR-event-only in canonical; labelling it for migration is a mistake.
    case_dir = _write_case(
        tmp_path, _canonical_bytes(),
        "name: bad\nsteps:\n  - task_key: 'MRDR#0001'\n    routing:\n      migration: infra_agent\n",
    )
    with pytest.raises(CorpusError, match="not Y"):
        load_case(case_dir)


def test_missing_ground_truth_raises(tmp_path: Path) -> None:
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    (case_dir / "plan.xlsx").write_bytes(_canonical_bytes())
    with pytest.raises(CorpusError, match="missing ground_truth.yaml"):
        load_case(case_dir)
