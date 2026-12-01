# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""CLI entry point for the orchestrator routing eval.

Runs the *real* coordination agent (real Bedrock LLM) against each corpus case ×
scenario, scores the observed routing against the hand-authored ground truth,
prints a report, and optionally writes JSON / markdown artifacts.

Requires valid AWS credentials with Bedrock access in ``eu-central-1`` (the model
calls are real; only DynamoDB/S3 are mocked). Costs tokens per case.

Usage::

    # Run everything (all corpus cases, each under every scenario they declare)
    python -m app.coordination_agent.eval.run_eval

    # A single case, single scenario
    python -m app.coordination_agent.eval.run_eval --case canonical_failover --scenario dr_event

    # Cheaper smoke run + artifacts + accuracy gate for CI
    python -m app.coordination_agent.eval.run_eval \
        --model-id eu.anthropic.claude-sonnet-4-5-20250929-v1:0 \
        --json-out eval_result.json --md-out eval_result.md \
        --min-accuracy 0.9

Exit codes: 0 = ran (and met --min-accuracy if set); 1 = accuracy gate failed;
2 = one or more cases errored during execution.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from app.coordination_agent.eval.corpus_loader import CorpusCase, cases_by_name, load_corpus
from app.coordination_agent.eval.report import to_console, to_json, to_markdown
from app.coordination_agent.eval.runner import RunConfig, run_case
from app.coordination_agent.eval.scorer import CaseScore, aggregate, score_case


def _select_runs(
    cases: list[CorpusCase], only_case: str | None, only_scenario: str | None
) -> list[tuple[CorpusCase, str]]:
    """Expand cases into (case, scenario) run pairs, applying filters.

    A case is run under each scenario for which it has at least one in-scope,
    labelled step (unless ``--scenario`` restricts it).
    """
    runs: list[tuple[CorpusCase, str]] = []
    for case in cases:
        if only_case and case.name != only_case:
            continue
        for scenario in case.scenarios():
            if only_scenario and scenario != only_scenario:
                continue
            runs.append((case, scenario))
    return runs


def main() -> int:
    parser = argparse.ArgumentParser(description="MRDR orchestrator routing eval")
    parser.add_argument("--case", "--plan", dest="case", default=None,
                        help="Run only this corpus case (by name slug).")
    parser.add_argument("--scenario", default=None,
                        choices=["migration", "initial_test", "annual_test", "dr_event"],
                        help="Run only this scenario.")
    parser.add_argument("--model-id", default=None,
                        help="Override the coordinator's Bedrock model id (e.g. a cheaper Sonnet for smoke runs).")
    parser.add_argument("--max-tokens", type=int, default=None, help="Optional max_tokens cap per model call.")
    parser.add_argument("--json-out", type=Path, default=None, help="Write full results as JSON here.")
    parser.add_argument("--md-out", type=Path, default=None, help="Write a markdown report here.")
    parser.add_argument("--min-accuracy", type=float, default=None,
                        help="Fail (exit 1) if micro routing accuracy is below this threshold [0,1].")
    args = parser.parse_args()

    cases = load_corpus()
    if args.case and args.case not in cases_by_name():
        parser.error(f"unknown case {args.case!r}; choices: {sorted(cases_by_name())}")

    runs = _select_runs(cases, args.case, args.scenario)
    if not runs:
        parser.error("no case × scenario pairs matched the given filters")

    scores: list[CaseScore] = []
    for case, scenario in runs:
        print(f"→ running {case.name} [{scenario}] ...", file=sys.stderr, flush=True)
        config = RunConfig(scenario=scenario, model_id=args.model_id, max_tokens=args.max_tokens)
        gt = case.ground_truth(scenario)
        try:
            recorder = run_case(case, config)
            scores.append(score_case(case.name, scenario, gt, recorder.trace))
        except Exception as exc:  # noqa: BLE001 - record and continue; one bad case shouldn't sink the run
            scores.append(score_case(case.name, scenario, gt, trace=None, error=f"{type(exc).__name__}: {exc}"))  # type: ignore[arg-type]

    agg = aggregate(scores)
    print(to_console(scores, agg))

    if args.json_out:
        args.json_out.write_text(to_json(scores, agg))
        print(f"wrote JSON → {args.json_out}", file=sys.stderr)
    if args.md_out:
        args.md_out.write_text(to_markdown(scores, agg))
        print(f"wrote markdown → {args.md_out}", file=sys.stderr)

    if agg.errored:
        return 2
    if args.min_accuracy is not None and agg.micro_routing_accuracy < args.min_accuracy:
        print(
            f"FAIL: micro routing accuracy {agg.micro_routing_accuracy:.3f} "
            f"< threshold {args.min_accuracy:.3f}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
