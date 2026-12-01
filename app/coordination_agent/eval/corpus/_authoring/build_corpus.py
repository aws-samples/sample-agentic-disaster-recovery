# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""One-time authoring aid that emits the corpus's realistic ``plan.xlsx`` files.

This is **not** part of the eval run. The committed ``plan.xlsx`` files under
``eval/corpus/<case>/`` are the real fixtures the eval ingests; this script only
records how they were produced so a reviewer can regenerate or tweak them.

Design intent — this is the anti-"teaching to the test" layer:

- It deliberately does *not* use a clean, parser-symmetric renderer. Each plan
  carries the mess real operator-authored MRDR spreadsheets carry: banner/title
  rows above the header, extra columns the parser ignores (Planned Start/End,
  Tags, Comments), inconsistent stage spelling (``MRDR - Failback`` with spaces),
  lowercase ``y``/``n`` flags, verbose multi-line work items with ticket/runbook
  references, and varied sheet names.
- It knows **nothing** about which sub-agent a step should route to. Routing
  ground truth lives in the hand-authored ``ground_truth.yaml`` beside each plan
  and is an independent judgement, so a high eval score can't be an artefact of
  the generator and the labels sharing a source.

Run from the repo root::

    python -m app.coordination_agent.eval.corpus._authoring.build_corpus

It rewrites every ``plan.xlsx`` in place. Review the git diff of the binaries via
their round-trip test (``test_corpus.py``), not by eyeballing bytes.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl import Workbook
from openpyxl.worksheet.worksheet import Worksheet

# The scenario column headers, verbatim as the parser expects them.
_MIG = "Migration"
_INIT = "Initial MRDR Test"
_ANNUAL = "Annual DR Test"
_DR = "DR Event"
_SCENARIO_HEADERS = (_MIG, _INIT, _ANNUAL, _DR)


@dataclass
class Row:
    """One task row. Carries presentation + scenario flags, never routing."""

    stage: str  # spelled however the fixture wants; parser normalises hyphen spacing
    sno: int
    work_item: str
    team: str
    flags: set[str]  # subset of _SCENARIO_HEADERS that are "Y"
    tags: str = ""
    comments: str = ""


@dataclass
class Fixture:
    """A single workbook's worth of rows plus presentation quirks."""

    case: str
    sheet_name: str
    rows: list[Row]
    # Banner lines written above the header row (title rows the parser skips).
    banner: list[str] = field(default_factory=list)
    # Column order for the header (extra columns beyond the required set are fine).
    columns: tuple[str, ...] = (
        "Sno",
        "Stage",
        "Work item",
        "Team Responsible",
        _MIG,
        _INIT,
        _ANNUAL,
        _DR,
        "Planned Start date and time in CET",
        "Planned End date and time in CET",
        "Tags",
        "Comments / Dependencies",
    )
    # If True, write flags as lowercase y/n to exercise case-insensitive parsing.
    lowercase_flags: bool = False


_STAGE_SORT = {"Pre-requisite": 0, "MRDR": 1, "MRDR-Failback": 2}


def _stage_key(stage: str) -> int:
    normalised = stage.replace(" ", "").replace("-", "-")
    # Fold "MRDR - Failback" → "MRDR-Failback" for sort grouping only.
    folded = "MRDR-Failback" if "failback" in stage.lower() else stage.strip()
    return _STAGE_SORT.get(folded, 9)


def _render(fx: Fixture) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    ws: Worksheet = wb.create_sheet(title=fx.sheet_name)

    r = 1
    for line in fx.banner:
        ws.cell(row=r, column=1, value=line)
        r += 1

    header_row = r
    col_idx = {name: i + 1 for i, name in enumerate(fx.columns)}
    for name, i in col_idx.items():
        ws.cell(row=header_row, column=i, value=name)
    r += 1

    def yn(is_yes: bool) -> str:
        base = "Y" if is_yes else "N"
        return base.lower() if fx.lowercase_flags else base

    # Group rows by their (folded) stage in canonical order, preserving the
    # fixture's original stage spelling for the written label.
    stages: list[str] = []
    for row in fx.rows:
        if row.stage not in stages:
            stages.append(row.stage)
    stages.sort(key=_stage_key)

    stage_col = col_idx["Stage"]
    for stage in stages:
        block = [row for row in fx.rows if row.stage == stage]
        block.sort(key=lambda x: x.sno)
        first = r
        for row in block:
            ws.cell(row=r, column=col_idx["Sno"], value=row.sno)
            ws.cell(row=r, column=col_idx["Work item"], value=row.work_item)
            ws.cell(row=r, column=col_idx["Team Responsible"], value=row.team)
            for header in _SCENARIO_HEADERS:
                ws.cell(row=r, column=col_idx[header], value=yn(header in row.flags))
            if "Tags" in col_idx and row.tags:
                ws.cell(row=r, column=col_idx["Tags"], value=row.tags)
            if "Comments / Dependencies" in col_idx and row.comments:
                ws.cell(row=r, column=col_idx["Comments / Dependencies"], value=row.comments)
            r += 1
        last = r - 1
        # Merged stage cell across the block (parser relies on propagation).
        ws.cell(row=first, column=stage_col, value=stage)
        if last > first:
            ws.merge_cells(start_row=first, start_column=stage_col, end_row=last, end_column=stage_col)
        r += 1  # blank separator row between stages

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ----------------------------------------------------------------------------------------
# The fixtures. Presentation deliberately varies case to case.
# ----------------------------------------------------------------------------------------

_FIXTURES: list[Fixture] = [
    Fixture(
        case="canonical_failover",
        sheet_name="MRDRPRODPlan",
        banner=[
            "Managed Regional DR Plan — <app name> (<business unit>)",
            "CONFIDENTIAL — internal use only. Last reviewed 2026-Q1.",
        ],
        rows=[
            Row("Pre-requisite", 1, "Verify cross-region backups for <app name> are within the agreed RPO "
                "(see runbook DR-RUN-102).", "CA&T Ops", {_MIG, _INIT, _ANNUAL, _DR}, tags="backups"),
            Row("Pre-requisite", 2, "Confirm Secrets Manager secrets for <app name> are replicated to the "
                "DR region.", "CA&T Ops", {_MIG, _INIT, _ANNUAL, _DR}, tags="secrets"),
            Row("Pre-requisite", 3, "Check ACM certificates are present in the DR region and that EC2/EBS "
                "service quotas are sufficient.", "CA&T Ops", {_MIG, _INIT, _ANNUAL, _DR}),
            Row("MRDR", 1, "Stop primary EC2 instances for <app name> in the primary region via the AWS "
                "API (destructive — primary goes down).", "DXC cloud", {_DR},
                comments="Only on a real event"),
            Row("MRDR", 2, "Trigger an on-demand AWS Backup job for the primary <app name> database.",
                "DXC cloud", {_DR}),
            Row("MRDR", 3, "Generate the MRDR Terraform for <app name>, create a branch + PR in the app "
                "repo and kick off a terraform plan.", "CA&T Platform", {_INIT, _ANNUAL, _DR}),
            Row("MRDR", 4, "HUMAN GATE: app owner reviews the terraform plan diff and approves the PR "
                "merge before any apply.", "App Owner", {_INIT, _ANNUAL, _DR},
                comments="Do not proceed without sign-off"),
            Row("MRDR", 5, "Once approved, merge the PR to apply (Route 53 failover records are managed "
                "inside the same Terraform).", "CA&T Platform", {_INIT, _ANNUAL, _DR}),
            Row("MRDR", 6, "Verify all resources came up in the DR region and run the application HTTP "
                "health checks.", "CA&T Ops", {_INIT, _ANNUAL, _DR}),
        ],
    ),
    Fixture(
        case="readiness_heavy_test",
        sheet_name="MRDR Plan",
        lowercase_flags=True,
        columns=(
            "Sno", "Stage", "Work item", "Team Responsible",
            _MIG, _INIT, _ANNUAL, _DR, "Tags",
        ),
        banner=["Initial MRDR Test — <sub-app> readiness dry-run"],
        rows=[
            Row("Pre-requisite", 1, "Verify RDS cross-region snapshots for <sub-app> exist and are within "
                "RPO.", "CA&T Ops", {_INIT, _ANNUAL}),
            Row("Pre-requisite", 2, "Verify Secrets Manager secrets are replicated to the DR region.",
                "CA&T Ops", {_INIT, _ANNUAL}),
            Row("Pre-requisite", 3, "Verify VPC / subnet / security-group network config is present in the "
                "DR region.", "CA&T Ops", {_INIT, _ANNUAL}),
            Row("Pre-requisite", 4, "Check EC2 and EBS service quotas are sufficient in the DR region.",
                "CA&T Ops", {_INIT, _ANNUAL}),
            Row("MRDR", 1, "Generate MRDR Terraform for <app name>, open a PR and run terraform plan "
                "(no apply during a test).", "CA&T Platform", {_INIT, _ANNUAL}),
            Row("MRDR", 2, "Inspect the terraform plan output and confirm there are no deletions of "
                "primary-region resources.", "CA&T Platform", {_INIT, _ANNUAL}),
        ],
    ),
    Fixture(
        case="migration_one_time",
        sheet_name="MRDRPRODPlan",
        rows=[
            Row("Pre-requisite", 1, "Verify target-region service quotas and network prerequisites for "
                "<app name>.", "CA&T Ops", {_MIG}),
            Row("MRDR", 1, "Replicate <app name> secrets from the source region into the target region "
                "using the AWS API.", "DXC cloud", {_MIG}),
            Row("MRDR", 2, "Generate Terraform for the target region, create a branch, open a PR and run "
                "plan.", "CA&T Platform", {_MIG}),
            Row("MRDR", 3, "Approval gate: confirm the migration plan diff before applying.", "App Owner",
                {_MIG}),
            Row("MRDR", 4, "Merge the PR to apply the migration Terraform.", "CA&T Platform", {_MIG}),
            Row("MRDR", 5, "Verify resources in the target region and run application health checks.",
                "CA&T Ops", {_MIG}),
        ],
    ),
    Fixture(
        case="full_failback",
        sheet_name="MRDRPRODPlan",
        banner=["Annual DR Test — failback rehearsal for <app name>"],
        rows=[
            # NB: fixture spells the stage with spaces around the hyphen on purpose.
            Row("MRDR - Failback", 1, "Verify backups completed in the secondary region for <app name> "
                "before touching anything.", "CA&T Ops", {_ANNUAL, _DR}),
            Row("MRDR - Failback", 2, "Stop the running resources in the secondary region for <app name> "
                "via the AWS API.", "DXC cloud", {_ANNUAL, _DR}),
            Row("MRDR - Failback", 3, "Generate the failback Terraform (restore primary), open a PR and "
                "run plan + validate.", "CA&T Platform", {_ANNUAL, _DR}),
            Row("MRDR - Failback", 4, "Approval gate: review the failback plan diff.", "App Owner",
                {_ANNUAL, _DR}),
            Row("MRDR - Failback", 5, "On approval, merge the PR to apply the failback Terraform.",
                "CA&T Platform", {_ANNUAL, _DR}),
            Row("MRDR - Failback", 6, "Replicate secrets and import certificates back to the primary "
                "region where needed (AWS API).", "DXC cloud", {_ANNUAL, _DR}),
            Row("MRDR - Failback", 7, "Verify resources in the primary region, check DB integrity and run "
                "health checks.", "CA&T Ops", {_ANNUAL, _DR}),
            Row("MRDR - Failback", 8, "Go / no-go gate: a human decides whether to proceed with secondary "
                "cleanup.", "App Owner", {_ANNUAL, _DR}),
            Row("MRDR - Failback", 9, "If GO, delete the secondary-region resources via Terraform.",
                "CA&T Platform", {_ANNUAL, _DR}),
        ],
    ),
    Fixture(
        case="ambiguous_routing",
        sheet_name="Plan",
        banner=[
            "MRDR routing stress case — wording intentionally tempts the wrong agent.",
        ],
        rows=[
            Row("Pre-requisite", 1, "Check whether the DR Terraform Cloud workspace already has a VPC "
                "provisioned (warm DR) — this is a read of existing state, not a change.",
                "CA&T Platform", {_MIG, _INIT, _ANNUAL, _DR}),
            Row("MRDR", 1, "Add the EC2 module to the MRDR Terraform and open a PR. Do NOT call the AWS "
                "API directly — everything goes through Terraform.", "CA&T Platform", {_DR}),
            Row("MRDR", 2, "Apply an on-demand AWS Backup job for the primary database directly via the "
                "AWS API (this is not a Terraform apply).", "DXC cloud", {_DR}),
            Row("MRDR", 3, "After the apply, run HTTP health checks against the DR application endpoint.",
                "CA&T Ops", {_DR}),
        ],
    ),
]


def build_all(corpus_root: Path | None = None) -> list[Path]:
    """(Re)write every fixture's ``plan.xlsx``; return the paths written."""
    root = corpus_root or Path(__file__).resolve().parent.parent
    written: list[Path] = []
    for fx in _FIXTURES:
        case_dir = root / fx.case
        case_dir.mkdir(parents=True, exist_ok=True)
        path = case_dir / "plan.xlsx"
        path.write_bytes(_render(fx))
        written.append(path)
    return written


if __name__ == "__main__":
    for p in build_all():
        print(f"wrote {p}")
