# MRDR Orchestrator Routing Eval

Evaluates whether the **coordination agent** routes each MRDR-plan step to the
correct sub-agent, in the correct order. It runs the *real* coordinator (real
Bedrock LLM, real system prompt, real local tools, real state store) against a
**corpus of realistic, hand-authored MRDR plans**, records what the model
actually did, and scores it against independently hand-labelled ground truth.

This is a **black-box eval**, not a unit test: the coordinator ingests real
`.xlsx` bytes through the production parser and decides routing itself. Only two
things are substituted vs. production:

1. **Sub-agents** → recording stubs (`recorder.py`) that log each invocation and
   return a canned success envelope. No live AgentCore Gateway / Lambda / AWS
   side effects.
2. **DynamoDB + S3** → an in-process `moto` server, reached via per-service
   endpoint env vars. **Bedrock traffic is left on real AWS**, so the routing
   decisions are genuine.

## Why a corpus instead of a generator

An earlier version generated each plan and its ground truth from a single
`PlanSpec` object. That guaranteed they never drifted — but it also meant the
eval largely measured whether *our renderer* and *our parser* agreed, on inputs
we thought to produce. Two problems: the plans only ever contained structure we
anticipated, and the "expected answer" shared a source with the plan, so it
couldn't independently surprise us.

The corpus fixes both:

- The `plan.xlsx` files are **realistic and messy** — banner/title rows above the
  header, extra columns the parser ignores (Planned Start/End, Tags, Comments),
  inconsistent stage spelling (`MRDR - Failback`), lowercase `y`/`n` flags,
  verbose multi-line work items with runbook references, varied sheet names.
- The `ground_truth.yaml` beside each plan is an **independent human judgement**
  of routing, keyed by the task key the production parser emits. It is not
  derived from the workbook, so a high score means the coordinator agrees with a
  human on a real-shaped plan.

## Layout

```
eval/
├── corpus/
│   ├── <case>/
│   │   ├── plan.xlsx           # realistic fixture — the bytes the eval ingests
│   │   └── ground_truth.yaml   # independent, hand-authored routing labels
│   └── _authoring/
│       └── build_corpus.py     # one-time aid that (re)emits the plan.xlsx files
├── corpus_loader.py            # loads + validates a case (plan bytes + ground truth)
├── plan_types.py               # scenario keys/columns + valid routing targets
├── recorder.py                 # recording sub-agent stubs + RoutingTrace
├── runner.py                   # drives the real coordinator against one case × scenario
├── scorer.py                   # routing accuracy, order (LCS), per-agent P/R/F1
├── report.py                   # console / JSON / markdown renderers
├── run_eval.py                 # CLI entry point
└── tests/                      # deterministic tests (no live LLM)
```

## Ground-truth model

Each `ground_truth.yaml` lists steps by `task_key` (`{stage}#{sno:04d}`, exactly
as the parser emits) with a `routing` value: a single sub-agent name
(`readiness_agent` / `infra_agent` / `code_agent` / `validation_agent`, or
`approval_gate` for a pure human-approval step), or a `scenario → agent` map when
routing differs across scenarios. The loader validates every key against the
parsed plan and rejects labels for scenarios a row isn't flagged `Y` for, so a
fixture that drifts from its labels fails loudly.

## Metrics

- **Routing accuracy** (headline) — fraction of in-scope, labelled tasks routed
  to the correct sub-agent, read from the coordinator's
  `update_task_status(routed_to=...)` calls. Reported micro (pooled over tasks)
  and macro (mean over cases).
- **Order correctness** — LCS ratio between the expected sub-agent phase order
  and the observed invocation order (consecutive repeats collapsed, so batching
  doesn't penalize). `approval_gate` steps are excluded.
- **Per-agent precision / recall / F1** — surfaces systematic confusions
  (e.g. infra vs. code). A task the coordinator never routes counts as a miss.

## Running

Requires AWS credentials with **Bedrock access in `eu-central-1`** (model calls
are real and cost tokens; DynamoDB/S3 are mocked). Run from the repo root.

```bash
# Everything (all cases × every scenario they declare)
python -m app.coordination_agent.eval.run_eval

# One case, one scenario
python -m app.coordination_agent.eval.run_eval --case canonical_failover --scenario dr_event

# Cheaper smoke run with a Sonnet model + artifacts + accuracy gate
python -m app.coordination_agent.eval.run_eval \
    --model-id eu.anthropic.claude-sonnet-4-5-20250929-v1:0 \
    --json-out eval_result.json --md-out eval_result.md \
    --min-accuracy 0.9
```

Exit codes: `0` ran and met `--min-accuracy` (if set); `1` accuracy gate failed;
`2` one or more cases errored during execution.

## Deterministic tests (no LLM, free, offline)

```bash
python -m pytest app/coordination_agent/eval/tests/ -q
```

These cover corpus loading + validation (every `plan.xlsx` round-trips through
the production parser, ground-truth keys exist and are in scope), scorer math,
recorder attribution, and the runner's moto/bootstrap wiring — everything up to
the live agent loop.

## Adding a case

1. Add rows to a new `Fixture` in `corpus/_authoring/build_corpus.py` and run
   `python -m app.coordination_agent.eval.corpus._authoring.build_corpus` to emit
   `corpus/<case>/plan.xlsx`. (Or drop in a real anonymized `.xlsx` directly.)
2. Hand-author `corpus/<case>/ground_truth.yaml` — decide routing yourself; don't
   copy it out of the fixture code.
3. `test_corpus.py` then asserts the plan parses and its labels line up with the
   parser's output. `run_eval` picks the case up automatically.

> This package follows the repo convention of PEP-420 namespace packages — there
> are no `__init__.py` files (they're gitignored repo-wide). Import concrete
> modules directly.

## CI/CD (future)

Wire two tiers when ready:
- **per-commit**: `pytest app/coordination_agent/eval/tests/` (fast, free).
- **nightly/manual**: `run_eval --min-accuracy <threshold> --json-out ... --md-out ...`
  on a runner with Bedrock creds; publish the artifacts and gate on accuracy.
