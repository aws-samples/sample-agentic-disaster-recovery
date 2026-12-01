# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Score an observed :class:`RoutingTrace` against a plan's ground truth.

Three families of metric, from strictest to loosest:

- **Routing accuracy** — of the in-scope tasks with a declared expectation, what
  fraction did the coordinator route to the correct sub-agent? This is the
  headline number. Measured from the ``update_task_status(routed_to=...)`` calls
  (the coordinator's declared dispatch decision).

- **Order correctness** — did the sub-agents get invoked in the right *relative*
  order? We compare the sequence of expected agents (deduplicated to consecutive
  runs) against the observed invocation order using a longest-common-subsequence
  ratio, so a single misordered step doesn't zero out the score.

- **Per-agent precision / recall** — treating "route task T to agent A" as a
  labelled prediction, standard precision/recall/F1 per sub-agent. Surfaces
  systematic confusions (e.g. infra vs. code).

A task that the coordinator never routed at all counts as a miss for routing
accuracy and recall, and is reported explicitly under ``missing_task_keys``.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from pydantic import BaseModel, Field

from app.coordination_agent.eval.recorder import RoutingTrace


class TaskOutcome(BaseModel):
    """Per-task comparison of expected vs. observed routing."""

    task_key: str
    expected_agent: str
    routed_to: str | None = None
    correct: bool


class PerAgentMetric(BaseModel):
    """Precision / recall / F1 for one agent label."""

    agent: str
    true_positives: int
    false_positives: int
    false_negatives: int
    precision: float
    recall: float
    f1: float


class CaseScore(BaseModel):
    """Full scoring result for one plan × scenario run."""

    case_name: str
    scenario: str

    total_expected: int = Field(..., description="In-scope tasks with a ground-truth expectation.")
    routed_correct: int
    routing_accuracy: float

    order_ratio: float = Field(..., description="LCS-based relative-order score in [0,1].")
    expected_order: list[str] = Field(default_factory=list)
    observed_order: list[str] = Field(default_factory=list)

    per_agent: list[PerAgentMetric] = Field(default_factory=list)
    task_outcomes: list[TaskOutcome] = Field(default_factory=list)
    missing_task_keys: list[str] = Field(default_factory=list)

    error: str | None = Field(default=None, description="Populated if the run failed to execute.")

    @property
    def passed(self) -> bool:
        """A case passes when every in-scope expectation was routed correctly."""
        return self.error is None and self.total_expected > 0 and self.routed_correct == self.total_expected


def _lcs_len(a: list[str], b: list[str]) -> int:
    """Length of the longest common subsequence of two label lists."""
    if not a or not b:
        return 0
    prev = [0] * (len(b) + 1)
    for x in a:
        curr = [0] * (len(b) + 1)
        for j, y in enumerate(b, start=1):
            curr[j] = prev[j - 1] + 1 if x == y else max(prev[j], curr[j - 1])
        prev = curr
    return prev[-1]


def _collapse_runs(labels: list[str]) -> list[str]:
    """Collapse consecutive duplicates: [r,r,c,c,i] -> [r,c,i].

    Ordering is judged at the granularity of "which agent phase came first",
    which is what the workflow ordering actually constrains — not how many tasks
    each phase batched.
    """
    out: list[str] = []
    for label in labels:
        if not out or out[-1] != label:
            out.append(label)
    return out


def score_case(
    case_name: str,
    scenario: str,
    ground_truth: list[dict[str, str]],
    trace: RoutingTrace,
    error: str | None = None,
) -> CaseScore:
    """Compare ``trace`` against ``ground_truth`` (ordered list of
    ``{task_key, expected_agent}``)."""
    if error is not None:
        return CaseScore(
            case_name=case_name, scenario=scenario, total_expected=len(ground_truth),
            routed_correct=0, routing_accuracy=0.0, order_ratio=0.0, error=error,
        )

    # -- Routing accuracy + per-task outcomes -----------------------------------------
    outcomes: list[TaskOutcome] = []
    missing: list[str] = []
    for entry in ground_truth:
        tk = entry["task_key"]
        expected = entry["expected_agent"]
        routed = trace.routed_agent_for(tk)
        if routed is None:
            missing.append(tk)
        outcomes.append(
            TaskOutcome(
                task_key=tk, expected_agent=expected,
                routed_to=routed, correct=(routed == expected),
            )
        )

    total = len(ground_truth)
    correct = sum(1 for o in outcomes if o.correct)
    accuracy = correct / total if total else 0.0

    # -- Order correctness (LCS ratio on collapsed agent runs) ------------------------
    # Expected order excludes approval_gate steps, which aren't sub-agent invocations.
    expected_order = _collapse_runs(
        [e["expected_agent"] for e in ground_truth if e["expected_agent"] != "approval_gate"]
    )
    observed_order = _collapse_runs(trace.invocation_order())
    if expected_order:
        order_ratio = _lcs_len(expected_order, observed_order) / len(expected_order)
    else:
        order_ratio = 1.0

    # -- Per-agent precision / recall -------------------------------------------------
    per_agent = _per_agent_metrics(outcomes)

    return CaseScore(
        case_name=case_name,
        scenario=scenario,
        total_expected=total,
        routed_correct=correct,
        routing_accuracy=accuracy,
        order_ratio=order_ratio,
        expected_order=expected_order,
        observed_order=observed_order,
        per_agent=per_agent,
        task_outcomes=outcomes,
        missing_task_keys=missing,
    )


def _per_agent_metrics(outcomes: list[TaskOutcome]) -> list[PerAgentMetric]:
    """Standard TP/FP/FN precision-recall per agent label."""
    tp: dict[str, int] = defaultdict(int)
    fp: dict[str, int] = defaultdict(int)
    fn: dict[str, int] = defaultdict(int)
    labels: set[str] = set()

    for o in outcomes:
        labels.add(o.expected_agent)
        if o.routed_to:
            labels.add(o.routed_to)
        if o.correct:
            tp[o.expected_agent] += 1
        else:
            fn[o.expected_agent] += 1  # expected this agent, didn't get it
            if o.routed_to:
                fp[o.routed_to] += 1  # predicted this agent, was wrong

    metrics: list[PerAgentMetric] = []
    for agent in sorted(labels):
        t, f_p, f_n = tp[agent], fp[agent], fn[agent]
        precision = t / (t + f_p) if (t + f_p) else 0.0
        recall = t / (t + f_n) if (t + f_n) else 0.0
        f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
        metrics.append(
            PerAgentMetric(
                agent=agent, true_positives=t, false_positives=f_p, false_negatives=f_n,
                precision=precision, recall=recall, f1=f1,
            )
        )
    return metrics


class Aggregate(BaseModel):
    """Roll-up across many case scores."""

    cases: int
    passed: int
    errored: int
    micro_routing_accuracy: float = Field(..., description="Correct routes / total expectations across all cases.")
    macro_routing_accuracy: float = Field(..., description="Mean of per-case routing accuracy.")
    mean_order_ratio: float
    per_agent: list[PerAgentMetric] = Field(default_factory=list)


def aggregate(scores: list[CaseScore]) -> Aggregate:
    """Combine per-case scores into micro/macro roll-ups."""
    runnable = [s for s in scores if s.error is None]
    errored = len(scores) - len(runnable)

    total_expected = sum(s.total_expected for s in runnable)
    total_correct = sum(s.routed_correct for s in runnable)
    micro = total_correct / total_expected if total_expected else 0.0
    macro = (sum(s.routing_accuracy for s in runnable) / len(runnable)) if runnable else 0.0
    mean_order = (sum(s.order_ratio for s in runnable) / len(runnable)) if runnable else 0.0

    # Pool per-agent counts across cases.
    tp: dict[str, int] = defaultdict(int)
    fp: dict[str, int] = defaultdict(int)
    fn: dict[str, int] = defaultdict(int)
    for s in runnable:
        for m in s.per_agent:
            tp[m.agent] += m.true_positives
            fp[m.agent] += m.false_positives
            fn[m.agent] += m.false_negatives

    pooled: list[PerAgentMetric] = []
    for agent in sorted(set(tp) | set(fp) | set(fn)):
        t, f_p, f_n = tp[agent], fp[agent], fn[agent]
        precision = t / (t + f_p) if (t + f_p) else 0.0
        recall = t / (t + f_n) if (t + f_n) else 0.0
        f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
        pooled.append(
            PerAgentMetric(
                agent=agent, true_positives=t, false_positives=f_p, false_negatives=f_n,
                precision=precision, recall=recall, f1=f1,
            )
        )

    return Aggregate(
        cases=len(scores),
        passed=sum(1 for s in scores if s.passed),
        errored=errored,
        micro_routing_accuracy=micro,
        macro_routing_accuracy=macro,
        mean_order_ratio=mean_order,
        per_agent=pooled,
    )


__all__ = [
    "Aggregate",
    "CaseScore",
    "PerAgentMetric",
    "TaskOutcome",
    "aggregate",
    "score_case",
]
