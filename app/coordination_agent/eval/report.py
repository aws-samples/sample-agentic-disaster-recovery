# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Render eval results as JSON and a human-readable console/markdown report."""

from __future__ import annotations

import json
from typing import Any

from app.coordination_agent.eval.scorer import Aggregate, CaseScore


def to_json(scores: list[CaseScore], agg: Aggregate) -> str:
    """Serialize the full result set to a JSON string (stable, sorted keys)."""
    payload: dict[str, Any] = {
        "summary": agg.model_dump(),
        "cases": [s.model_dump() for s in scores],
    }
    return json.dumps(payload, indent=2, sort_keys=True)


def _pct(x: float) -> str:
    return f"{x * 100:.1f}%"


def to_markdown(scores: list[CaseScore], agg: Aggregate) -> str:
    """A markdown report suitable for CI artifacts / PR comments."""
    lines: list[str] = []
    lines.append("# MRDR Orchestrator Routing Eval\n")
    lines.append("## Summary\n")
    lines.append(f"- Cases: **{agg.cases}** (passed: **{agg.passed}**, errored: **{agg.errored}**)")
    lines.append(f"- Routing accuracy (micro): **{_pct(agg.micro_routing_accuracy)}**")
    lines.append(f"- Routing accuracy (macro): **{_pct(agg.macro_routing_accuracy)}**")
    lines.append(f"- Mean order correctness: **{_pct(agg.mean_order_ratio)}**\n")

    if agg.per_agent:
        lines.append("### Per-agent precision / recall\n")
        lines.append("| Agent | TP | FP | FN | Precision | Recall | F1 |")
        lines.append("|---|---|---|---|---|---|---|")
        for m in agg.per_agent:
            lines.append(
                f"| {m.agent} | {m.true_positives} | {m.false_positives} | {m.false_negatives} "
                f"| {_pct(m.precision)} | {_pct(m.recall)} | {_pct(m.f1)} |"
            )
        lines.append("")

    lines.append("## Cases\n")
    for s in scores:
        status = "ERROR" if s.error else ("PASS" if s.passed else "FAIL")
        lines.append(f"### {s.case_name} [{s.scenario}] — {status}\n")
        if s.error:
            lines.append(f"> execution error: `{s.error}`\n")
            continue
        lines.append(
            f"- Routing: {s.routed_correct}/{s.total_expected} "
            f"({_pct(s.routing_accuracy)}); order {_pct(s.order_ratio)}"
        )
        lines.append(f"- Expected order: `{' → '.join(s.expected_order) or '(none)'}`")
        lines.append(f"- Observed order: `{' → '.join(s.observed_order) or '(none)'}`")
        if s.missing_task_keys:
            lines.append(f"- ⚠️ Never routed: `{', '.join(s.missing_task_keys)}`")
        wrong = [o for o in s.task_outcomes if not o.correct]
        if wrong:
            lines.append("- Misroutes:")
            for o in wrong:
                lines.append(
                    f"  - `{o.task_key}`: expected **{o.expected_agent}**, got **{o.routed_to or '(none)'}**"
                )
        lines.append("")

    return "\n".join(lines)


def to_console(scores: list[CaseScore], agg: Aggregate) -> str:
    """A compact plain-text summary for terminal output."""
    lines: list[str] = []
    lines.append("=" * 64)
    lines.append("MRDR ORCHESTRATOR ROUTING EVAL")
    lines.append("=" * 64)
    for s in scores:
        status = "ERROR" if s.error else ("PASS" if s.passed else "FAIL")
        head = f"[{status}] {s.case_name} ({s.scenario})"
        if s.error:
            lines.append(f"{head}: {s.error}")
            continue
        lines.append(
            f"{head}: routing {s.routed_correct}/{s.total_expected} "
            f"({_pct(s.routing_accuracy)}), order {_pct(s.order_ratio)}"
        )
        for o in s.task_outcomes:
            if not o.correct:
                lines.append(f"    miss {o.task_key}: expected {o.expected_agent}, got {o.routed_to or '(none)'}")
    lines.append("-" * 64)
    lines.append(
        f"TOTAL: {agg.passed}/{agg.cases} cases passed | "
        f"routing micro {_pct(agg.micro_routing_accuracy)} macro {_pct(agg.macro_routing_accuracy)} | "
        f"order {_pct(agg.mean_order_ratio)}"
    )
    if agg.errored:
        lines.append(f"       {agg.errored} case(s) errored (see above)")
    lines.append("=" * 64)
    return "\n".join(lines)


__all__ = ["to_console", "to_json", "to_markdown"]
