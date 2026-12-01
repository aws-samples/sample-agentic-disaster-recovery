# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for ``mrdr_parser`` — covers S02/T1 acceptance criteria.

Synthetic workbooks are built in-memory via openpyxl; no real customer xlsx is
required. Each fixture is small and targeted at a specific acceptance
criterion.
"""

from __future__ import annotations

import io
from datetime import datetime

import openpyxl
import pytest
from openpyxl import Workbook

from app.coordination_agent.mrdr_parser import (
    SCENARIO_COLUMN_HEADERS,
    MrdrPlan,
    MrdrTask,
    parse_mrdr_xlsx_bytes,
)


# -- Synthetic-workbook helpers -----------------------------------------------------------


# Column order we use for every synthetic fixture. Keep in sync with
# ``_populate_row`` below.
COLUMNS: list[str] = [
    "Sno",
    "Stage",
    "Migration",
    "Initial MRDR Test",
    "Annual DR Test",
    "DR Event",
    "Work item",
    "Team Responsible",
    "Planned Start",
    "Planned End",
    "tags",
]


def _new_workbook(sheet_name: str = "MRDRPRODPlan") -> tuple[Workbook, Any]:  # type: ignore[name-defined]
    wb = Workbook()
    # Remove default sheet and create the task sheet.
    wb.remove(wb.active)
    ws = wb.create_sheet(title=sheet_name)
    # Header row at row 1.
    for col_idx, header in enumerate(COLUMNS, start=1):
        ws.cell(row=1, column=col_idx, value=header)
    return wb, ws


from typing import Any  # noqa: E402  (below the helpers to keep them focused)


def _populate_row(
    ws: Any,
    row: int,
    sno: int | None,
    stage: str | None,
    scenario: tuple[str, str, str, str],
    work_item: str,
    team: str | None = None,
    planned_start: datetime | None = None,
    planned_end: datetime | None = None,
    tags: str | None = None,
) -> None:
    ws.cell(row=row, column=1, value=sno)
    ws.cell(row=row, column=2, value=stage)
    for offset, flag in enumerate(scenario):
        ws.cell(row=row, column=3 + offset, value=flag)
    ws.cell(row=row, column=7, value=work_item)
    if team is not None:
        ws.cell(row=row, column=8, value=team)
    if planned_start is not None:
        ws.cell(row=row, column=9, value=planned_start)
    if planned_end is not None:
        ws.cell(row=row, column=10, value=planned_end)
    if tags is not None:
        ws.cell(row=row, column=11, value=tags)


def _workbook_to_bytes(wb: Workbook) -> bytes:
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


# -- AC 1: happy-path parse --------------------------------------------------------------


def test_happy_path_parse() -> None:
    wb, ws = _new_workbook()
    _populate_row(ws, 2, 1, "Pre-requisite", ("Y", "Y", "Y", "N"), "Provision VPC", "CA&T Platform")
    _populate_row(ws, 3, 2, None, ("N", "Y", "Y", "Y"), "Verify backups", "CA&T Ops")
    _populate_row(ws, 4, 1, "MRDR", ("N", "Y", "Y", "Y"), "Stop primary EC2s", "DXC cloud")

    # Merge the Stage column for Pre-requisite across rows 2-3.
    ws.merge_cells(start_row=2, start_column=2, end_row=3, end_column=2)

    plan = parse_mrdr_xlsx_bytes(_workbook_to_bytes(wb))

    assert isinstance(plan, MrdrPlan)
    assert plan.task_sheet_name == "MRDRPRODPlan"
    assert len(plan.tasks) == 3
    assert all(isinstance(t, MrdrTask) for t in plan.tasks)
    counts = plan.count_by_stage()
    assert counts == {"Pre-requisite": 2, "MRDR": 1}


# -- AC 2: invalid scenario value rejected -----------------------------------------------


def test_invalid_scenario_value_rejected() -> None:
    wb, ws = _new_workbook()
    _populate_row(
        ws, 2, 1, "Pre-requisite", ("Y", "Y", "Y", "Maybe"), "Provision VPC", "CA&T Platform",
    )

    with pytest.raises(ValueError) as exc_info:
        parse_mrdr_xlsx_bytes(_workbook_to_bytes(wb))

    # The error names both the row and the column.
    assert "2" in str(exc_info.value)
    assert "DR Event" in str(exc_info.value)


def test_empty_scenario_value_rejected() -> None:
    """Empty scenario cells are a common data-entry mistake and should fail loudly."""
    wb, ws = _new_workbook()
    _populate_row(ws, 2, 1, "Pre-requisite", ("Y", "Y", "", "N"), "x", "CA&T")
    with pytest.raises(ValueError) as exc_info:
        parse_mrdr_xlsx_bytes(_workbook_to_bytes(wb))
    assert "Annual DR Test" in str(exc_info.value)


# -- AC 3: merged-cell propagation -------------------------------------------------------


def test_merged_stage_cells_propagate() -> None:
    wb, ws = _new_workbook()
    # 5 pre-req tasks, all sharing a merged Stage cell.
    for i in range(5):
        _populate_row(ws, 2 + i, i + 1, None, ("Y", "Y", "Y", "Y"), f"task {i+1}", "CA&T")
    ws.cell(row=2, column=2, value="Pre-requisite")
    ws.merge_cells(start_row=2, start_column=2, end_row=6, end_column=2)

    plan = parse_mrdr_xlsx_bytes(_workbook_to_bytes(wb))

    assert len(plan.tasks) == 5
    for task in plan.tasks:
        assert task.stage == "Pre-requisite"


# -- AC 4: newlines preserved ------------------------------------------------------------


def test_embedded_newlines_preserved() -> None:
    wb, ws = _new_workbook()
    multiline = "Line 1\nLine 2\nLine 3 with more text"
    _populate_row(ws, 2, 1, "Pre-requisite", ("Y", "Y", "Y", "Y"), multiline, "CA&T")

    plan = parse_mrdr_xlsx_bytes(_workbook_to_bytes(wb))

    assert len(plan.tasks) == 1
    assert plan.tasks[0].work_item_raw == multiline
    assert "\n" in plan.tasks[0].work_item_raw


# -- AC 5: missing task sheet rejected ----------------------------------------------------


def test_missing_task_sheet_rejected() -> None:
    wb = Workbook()
    wb.remove(wb.active)
    ws = wb.create_sheet("TotallyDifferentSheet")
    ws.cell(row=1, column=1, value="x")

    with pytest.raises(ValueError) as exc_info:
        parse_mrdr_xlsx_bytes(_workbook_to_bytes(wb))

    assert "recognised task-list sheet" in str(exc_info.value).lower() or "task-list" in str(exc_info.value).lower()


# -- Additional coverage ------------------------------------------------------------------


def test_blank_rows_skipped() -> None:
    wb, ws = _new_workbook()
    _populate_row(ws, 2, 1, "Pre-requisite", ("Y", "Y", "Y", "Y"), "task 1", "CA&T")
    # Row 3 is a stage separator — all cells empty.
    _populate_row(ws, 4, 1, "MRDR", ("N", "Y", "Y", "Y"), "task 2", "CA&T")

    plan = parse_mrdr_xlsx_bytes(_workbook_to_bytes(wb))
    assert len(plan.tasks) == 2


def test_scenario_flags_parsed_correctly() -> None:
    wb, ws = _new_workbook()
    _populate_row(
        ws, 2, 1, "MRDR", ("Y", "N", "Y", "N"), "a task", "CA&T Ops",
    )

    plan = parse_mrdr_xlsx_bytes(_workbook_to_bytes(wb))
    flags = plan.tasks[0].scenario_flags

    assert flags["Migration"] is True
    assert flags["Initial MRDR Test"] is False
    assert flags["Annual DR Test"] is True
    assert flags["DR Event"] is False
    # All four headers present.
    assert set(flags.keys()) == set(SCENARIO_COLUMN_HEADERS)


def test_datetime_cells_parsed() -> None:
    wb, ws = _new_workbook()
    start = datetime(2026, 2, 28, 2, 0, 0)
    end = datetime(2026, 2, 28, 4, 30, 0)
    _populate_row(
        ws, 2, 1, "MRDR", ("N", "Y", "Y", "Y"), "Execute TF", "CA&T",
        planned_start=start, planned_end=end,
    )

    plan = parse_mrdr_xlsx_bytes(_workbook_to_bytes(wb))
    task = plan.tasks[0]

    assert task.planned_start == start
    assert task.planned_end == end


def test_lowercase_yn_accepted() -> None:
    wb, ws = _new_workbook()
    _populate_row(ws, 2, 1, "Pre-requisite", ("y", "n", "Y", "N"), "task", "CA&T")

    plan = parse_mrdr_xlsx_bytes(_workbook_to_bytes(wb))
    flags = plan.tasks[0].scenario_flags
    assert flags["Migration"] is True
    assert flags["Initial MRDR Test"] is False


def test_whitespace_stripped_from_yn() -> None:
    wb, ws = _new_workbook()
    _populate_row(ws, 2, 1, "Pre-requisite", (" Y ", "N", "Y", "N"), "task", "CA&T")

    plan = parse_mrdr_xlsx_bytes(_workbook_to_bytes(wb))
    assert plan.tasks[0].scenario_flags["Migration"] is True


def test_empty_stage_cell_rejected() -> None:
    """If the Stage column is blank AND not merged, we can't infer a stage."""
    wb, ws = _new_workbook()
    _populate_row(ws, 2, 1, None, ("Y", "Y", "Y", "Y"), "orphan task", "CA&T")

    with pytest.raises(ValueError) as exc_info:
        parse_mrdr_xlsx_bytes(_workbook_to_bytes(wb))
    assert "Stage" in str(exc_info.value)


def test_count_by_stage_helper() -> None:
    wb, ws = _new_workbook()
    # 2 pre-req, 3 MRDR, 1 failback.
    rows = [
        ("Pre-requisite", 1), ("Pre-requisite", 2),
        ("MRDR", 1), ("MRDR", 2), ("MRDR", 3),
        ("MRDR-Failback", 1),
    ]
    for idx, (stage, sno) in enumerate(rows, start=2):
        _populate_row(ws, idx, sno, stage, ("N", "Y", "Y", "Y"), f"task {idx}", "CA&T")

    plan = parse_mrdr_xlsx_bytes(_workbook_to_bytes(wb))
    assert plan.count_by_stage() == {"Pre-requisite": 2, "MRDR": 3, "MRDR-Failback": 1}


def test_all_sheet_names_exposed() -> None:
    wb = Workbook()
    wb.remove(wb.active)
    ws = wb.create_sheet("MRDRPRODPlan")
    for col_idx, header in enumerate(COLUMNS, start=1):
        ws.cell(row=1, column=col_idx, value=header)
    _populate_row(ws, 2, 1, "MRDR", ("N", "Y", "Y", "Y"), "task", "CA&T")
    # Add a strategy sheet to verify it's captured in sheet_names.
    wb.create_sheet("Restoration_Stgy_AnnualDR")

    plan = parse_mrdr_xlsx_bytes(_workbook_to_bytes(wb))
    assert "MRDRPRODPlan" in plan.sheet_names
    assert "Restoration_Stgy_AnnualDR" in plan.sheet_names


def test_task_sheet_candidate_variants() -> None:
    """Alternative sheet names from the candidate list are also accepted."""
    wb = Workbook()
    wb.remove(wb.active)
    ws = wb.create_sheet("MRDR Plan")  # alt name
    for col_idx, header in enumerate(COLUMNS, start=1):
        ws.cell(row=1, column=col_idx, value=header)
    _populate_row(ws, 2, 1, "MRDR", ("N", "Y", "Y", "Y"), "task", "CA&T")

    plan = parse_mrdr_xlsx_bytes(_workbook_to_bytes(wb))
    assert plan.task_sheet_name == "MRDR Plan"


# -- AC 6: unit tests pass — this file serves as the acceptance test.
