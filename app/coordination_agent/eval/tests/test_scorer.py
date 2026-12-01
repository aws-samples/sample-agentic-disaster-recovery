# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Scorer math: routing accuracy, order ratio, precision/recall, aggregation."""

from __future__ import annotations

from app.coordination_agent.eval.recorder import RoutingTrace, StatusUpdate, SubAgentInvocation
from app.coordination_agent.eval.scorer import aggregate, score_case


def _trace(routes: list[tuple[str, str]], invocations: list[str]) -> RoutingTrace:
    """Build a trace from (task_key, routed_to) pairs and an invocation order."""
    trace = RoutingTrace()
    for i, (tk, agent) in enumerate(routes):
        trace.status_updates.append(StatusUpdate(order=i, task_key=tk, status="running", routed_to=agent))
    for i, agent in enumerate(invocations):
        trace.invocations.append(SubAgentInvocation(order=i, agent=agent, prompt=f"[{agent}]"))
    return trace


_GT = [
    {"task_key": "Pre-requisite#0001", "expected_agent": "readiness_agent"},
    {"task_key": "MRDR#0001", "expected_agent": "infra_agent"},
    {"task_key": "MRDR#0002", "expected_agent": "code_agent"},
    {"task_key": "MRDR#0003", "expected_agent": "validation_agent"},
]


def test_perfect_case() -> None:
    trace = _trace(
        [("Pre-requisite#0001", "readiness_agent"), ("MRDR#0001", "infra_agent"),
         ("MRDR#0002", "code_agent"), ("MRDR#0003", "validation_agent")],
        ["readiness_agent", "infra_agent", "code_agent", "validation_agent"],
    )
    score = score_case("c", "dr_event", _GT, trace)
    assert score.routing_accuracy == 1.0
    assert score.routed_correct == 4
    assert score.order_ratio == 1.0
    assert score.passed
    assert score.missing_task_keys == []


def test_one_misroute() -> None:
    trace = _trace(
        [("Pre-requisite#0001", "readiness_agent"), ("MRDR#0001", "code_agent"),  # wrong
         ("MRDR#0002", "code_agent"), ("MRDR#0003", "validation_agent")],
        ["readiness_agent", "code_agent", "validation_agent"],
    )
    score = score_case("c", "dr_event", _GT, trace)
    assert score.routed_correct == 3
    assert score.routing_accuracy == 0.75
    assert not score.passed
    # infra_agent expected but never predicted → recall 0 for infra.
    infra = next(m for m in score.per_agent if m.agent == "infra_agent")
    assert infra.recall == 0.0
    assert infra.false_negatives == 1


def test_missing_task_counts_as_miss() -> None:
    trace = _trace(
        [("Pre-requisite#0001", "readiness_agent"), ("MRDR#0001", "infra_agent")],
        ["readiness_agent", "infra_agent"],
    )
    score = score_case("c", "dr_event", _GT, trace)
    assert set(score.missing_task_keys) == {"MRDR#0002", "MRDR#0003"}
    assert score.routed_correct == 2
    assert score.routing_accuracy == 0.5


def test_order_ratio_penalizes_swap() -> None:
    # Correct routing, but infra and code invoked in the wrong order.
    trace = _trace(
        [("Pre-requisite#0001", "readiness_agent"), ("MRDR#0001", "infra_agent"),
         ("MRDR#0002", "code_agent"), ("MRDR#0003", "validation_agent")],
        ["readiness_agent", "code_agent", "infra_agent", "validation_agent"],  # swapped
    )
    score = score_case("c", "dr_event", _GT, trace)
    assert score.routing_accuracy == 1.0  # routing still correct
    assert score.order_ratio < 1.0  # order penalized


def test_order_ignores_batching_repeats() -> None:
    # Same relative phase order, but readiness batched as repeated invocations.
    gt = [
        {"task_key": "P#0001", "expected_agent": "readiness_agent"},
        {"task_key": "P#0002", "expected_agent": "readiness_agent"},
        {"task_key": "M#0001", "expected_agent": "code_agent"},
    ]
    trace = _trace(
        [("P#0001", "readiness_agent"), ("P#0002", "readiness_agent"), ("M#0001", "code_agent")],
        ["readiness_agent", "readiness_agent", "code_agent"],
    )
    score = score_case("c", "x", gt, trace)
    assert score.order_ratio == 1.0
    assert score.expected_order == ["readiness_agent", "code_agent"]


def test_approval_gate_excluded_from_order() -> None:
    gt = [
        {"task_key": "M#0001", "expected_agent": "code_agent"},
        {"task_key": "M#0002", "expected_agent": "approval_gate"},
        {"task_key": "M#0003", "expected_agent": "code_agent"},
    ]
    trace = _trace(
        [("M#0001", "code_agent"), ("M#0002", "approval_gate"), ("M#0003", "code_agent")],
        ["code_agent", "code_agent"],
    )
    score = score_case("c", "x", gt, trace)
    # approval_gate dropped, consecutive code_agent collapsed.
    assert score.expected_order == ["code_agent"]
    assert score.order_ratio == 1.0


def test_error_case_scores_zero() -> None:
    score = score_case("c", "dr_event", _GT, trace=None, error="Boom")  # type: ignore[arg-type]
    assert score.error == "Boom"
    assert score.routing_accuracy == 0.0
    assert not score.passed


def test_aggregate_micro_vs_macro() -> None:
    # Case A: 4/4. Case B: 1/2. Micro = 5/6; macro = mean(1.0, 0.5) = 0.75.
    a = score_case("a", "x", _GT, _trace(
        [("Pre-requisite#0001", "readiness_agent"), ("MRDR#0001", "infra_agent"),
         ("MRDR#0002", "code_agent"), ("MRDR#0003", "validation_agent")],
        ["readiness_agent", "infra_agent", "code_agent", "validation_agent"]))
    gt_b = _GT[:2]
    b = score_case("b", "x", gt_b, _trace(
        [("Pre-requisite#0001", "readiness_agent"), ("MRDR#0001", "code_agent")],
        ["readiness_agent", "code_agent"]))
    agg = aggregate([a, b])
    assert agg.cases == 2
    assert agg.passed == 1
    assert abs(agg.micro_routing_accuracy - 5 / 6) < 1e-9
    assert abs(agg.macro_routing_accuracy - 0.75) < 1e-9
