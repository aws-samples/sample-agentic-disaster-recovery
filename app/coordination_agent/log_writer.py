# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Populated-log xlsx writer.

Takes the input plan's bytes + a map of per-task execution state and produces
an output workbook with:

- Sheet 1 (if present) — preserved verbatim.
- Sheet 2 (task-definition sheet) — preserved verbatim.
- Sheet 3 (populated log) — rewritten with a 20-column layout that overlays
  the plan rows with execution state (status, timestamps, duration, comments).
- Conditional formatting on the Status column (green/red/amber/grey).
- A short legend block below the data.

The writer is deterministic: given identical inputs it produces structurally
equivalent output (byte-identity is not guaranteed because openpyxl embeds
creation timestamps in the zipped package).
"""

from __future__ import annotations

import io
from datetime import datetime
from typing import Iterable, Mapping

from openpyxl import Workbook, load_workbook
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from app.coordination_agent.mrdr_parser import MrdrPlan, MrdrTask
from app.coordination_agent.state import TaskRow


# -- Layout constants -------------------------------------------------------------------


LOG_SHEET_NAME = "PopulatedLog"
"""Sheet-3 name when the writer creates the sheet from scratch. When the input
workbook already contains a third sheet, its existing name is preserved."""


# 20-column layout (design §5.5). Columns A–I mirror the plan; J–T are execution.
HEADERS: tuple[str, ...] = (
    # Plan columns (A–I)
    "Stage",                       # A
    "Sno",                         # B
    "Work item",                   # C
    "Team Responsible",            # D
    "Migration",                   # E
    "Initial MRDR Test",           # F
    "Annual DR Test",              # G
    "DR Event",                    # H
    "Tags",                        # I
    # Execution columns (J–T)
    "Status",                      # J
    "Attempts",                    # K
    "Routed To",                   # L
    "Action",                      # M
    "Planned Start",               # N
    "Planned End",                 # O
    "Actual Start",                # P
    "Actual End",                  # Q
    "Duration (min)",              # R
    "Comments",                    # S
    "Result Summary",              # T
)

STATUS_COL_IDX = 10  # 1-based; "Status" is column J (10th header).


# Fill colours for the Status column conditional formatting.
_FILL_DONE = PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid")
_FILL_FAILED = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")
_FILL_AWAITING = PatternFill(start_color="FFEB9C", end_color="FFEB9C", fill_type="solid")
_FILL_SKIPPED = PatternFill(start_color="D9D9D9", end_color="D9D9D9", fill_type="solid")


_STATUS_FILL_MAP: dict[str, PatternFill] = {
    "done": _FILL_DONE,
    "failed": _FILL_FAILED,
    "awaiting_approval": _FILL_AWAITING,
    "skipped": _FILL_SKIPPED,
    "skipped_dry_run": _FILL_SKIPPED,
}


# -- Helpers ----------------------------------------------------------------------------


def _iso_or_empty(value: str | datetime | None) -> str:
    """Format a timestamp for the sheet. ``datetime`` becomes ISO-8601, ``str``
    passes through, ``None`` becomes empty string."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _compute_duration_minutes(task: TaskRow) -> float | str:
    """Minutes, 1 decimal place. Empty string if either timestamp is missing."""
    if task.duration_seconds is not None:
        return round(task.duration_seconds / 60.0, 1)
    if not task.started_at or not task.ended_at:
        return ""
    try:
        start = datetime.fromisoformat(task.started_at.replace("Z", "+00:00"))
        end = datetime.fromisoformat(task.ended_at.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return ""
    return round((end - start).total_seconds() / 60.0, 1)


def _join_comments(comments: Iterable[Mapping[str, str]] | None) -> str:
    """Render ``{ts} {author}: {text}`` newline-separated."""
    if not comments:
        return ""
    lines: list[str] = []
    for c in comments:
        ts = c.get("ts", "")
        author = c.get("author", "")
        text = c.get("text", "")
        lines.append(f"{ts} {author}: {text}".strip())
    return "\n".join(lines)


def _task_key(stage: str, sno: int) -> str:
    """Same format as ``TaskRow.build_task_key`` — duplicated here to avoid a
    circular import if this module is loaded before :mod:`.state`."""
    return f"{stage}#{sno:04d}"


def _write_header_row(ws: Worksheet) -> None:
    header_font = Font(bold=True)
    for col_idx, header in enumerate(HEADERS, start=1):
        cell = ws.cell(row=1, column=col_idx, value=header)
        cell.font = header_font
        cell.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)


def _write_data_rows(
    ws: Worksheet,
    plan: MrdrPlan,
    task_states: Mapping[str, TaskRow],
) -> int:
    """Populate rows. Returns the 1-based index of the last data row."""
    row_idx = 1  # header is row 1; data starts at row 2
    for task in plan.tasks:
        row_idx += 1
        state = task_states.get(_task_key(task.stage, task.sno))

        # Plan columns
        ws.cell(row=row_idx, column=1, value=task.stage)
        ws.cell(row=row_idx, column=2, value=task.sno)
        ws.cell(row=row_idx, column=3, value=task.work_item_raw)
        ws.cell(row=row_idx, column=4, value=task.team_responsible_raw)
        # Scenario flags: translate bool → Y/N for human readers.
        ws.cell(
            row=row_idx, column=5,
            value="Y" if task.scenario_flags.get("Migration") else "N",
        )
        ws.cell(
            row=row_idx, column=6,
            value="Y" if task.scenario_flags.get("Initial MRDR Test") else "N",
        )
        ws.cell(
            row=row_idx, column=7,
            value="Y" if task.scenario_flags.get("Annual DR Test") else "N",
        )
        ws.cell(
            row=row_idx, column=8,
            value="Y" if task.scenario_flags.get("DR Event") else "N",
        )
        ws.cell(row=row_idx, column=9, value=task.tags_raw or "")

        # Execution columns (empty-string when state is absent — partial-state
        # handling per S07/T1 AC4).
        if state is None:
            for col in range(10, 21):
                ws.cell(row=row_idx, column=col, value="")
            continue

        ws.cell(row=row_idx, column=10, value=state.status)  # J Status
        ws.cell(row=row_idx, column=11, value=_count_attempts(state))  # K Attempts
        ws.cell(row=row_idx, column=12, value=state.routed_to or "")  # L Routed To
        # Action lives in the result dict when set by the sub-agent, otherwise
        # we fall back to the task's routed-to class. Keep it best-effort.
        action = ""
        if state.result and isinstance(state.result, dict):
            action = str(state.result.get("action", ""))
        ws.cell(row=row_idx, column=13, value=action)
        ws.cell(row=row_idx, column=14, value=_iso_or_empty(task.planned_start))
        ws.cell(row=row_idx, column=15, value=_iso_or_empty(task.planned_end))
        ws.cell(row=row_idx, column=16, value=_iso_or_empty(state.started_at))
        ws.cell(row=row_idx, column=17, value=_iso_or_empty(state.ended_at))
        ws.cell(row=row_idx, column=18, value=_compute_duration_minutes(state))
        ws.cell(row=row_idx, column=19, value=_join_comments(state.comments))
        ws.cell(
            row=row_idx, column=20,
            value=_summarise_result(state),
        )

    return row_idx


def _count_attempts(state: TaskRow) -> int:
    """Derive attempts count from the state row.

    Today the schema doesn't have an explicit ``attempts`` column; the coordinator
    counts transition cycles in comments. Until the schema adds a dedicated
    attribute we read ``state.attempts`` if present (via ``extra`` on the
    model) and fall back to 1 for terminal states / 0 for ``not_started``.
    """
    extra_attempts = getattr(state, "attempts", None)
    if isinstance(extra_attempts, int):
        return extra_attempts
    if state.status == "not_started":
        return 0
    return 1


def _summarise_result(state: TaskRow) -> str:
    """Short human-readable summary from the stored result/error fields."""
    if state.error:
        cls = state.error.get("class", "error")
        msg = state.error.get("message", "")
        return f"{cls}: {msg}" if msg else str(cls)
    if state.result:
        # Prefer an explicit ``summary`` key if the sub-agent set one.
        summary = state.result.get("summary")
        if summary:
            return str(summary)
        # Otherwise, show a single-line preview.
        preview = str(state.result)[:120]
        return preview
    return ""


def _apply_status_formatting(ws: Worksheet, last_data_row: int) -> None:
    """Attach CellIs rules to the Status column across the data range."""
    if last_data_row < 2:
        return
    status_col_letter = get_column_letter(STATUS_COL_IDX)
    status_range = f"{status_col_letter}2:{status_col_letter}{last_data_row}"

    ws.conditional_formatting.add(
        status_range,
        CellIsRule(operator="equal", formula=['"done"'], fill=_FILL_DONE),
    )
    ws.conditional_formatting.add(
        status_range,
        CellIsRule(operator="equal", formula=['"failed"'], fill=_FILL_FAILED),
    )
    ws.conditional_formatting.add(
        status_range,
        CellIsRule(
            operator="equal", formula=['"awaiting_approval"'], fill=_FILL_AWAITING,
        ),
    )
    ws.conditional_formatting.add(
        status_range,
        CellIsRule(operator="equal", formula=['"skipped"'], fill=_FILL_SKIPPED),
    )
    ws.conditional_formatting.add(
        status_range,
        CellIsRule(
            operator="equal", formula=['"skipped_dry_run"'], fill=_FILL_SKIPPED,
        ),
    )


def _write_legend(ws: Worksheet, last_data_row: int) -> int:
    """Write a 4-row legend starting two rows below the data. Returns the last
    row index used."""
    legend_start = last_data_row + 2
    ws.cell(row=legend_start, column=1, value="Legend").font = Font(bold=True)

    entries: list[tuple[str, PatternFill]] = [
        ("done", _FILL_DONE),
        ("failed", _FILL_FAILED),
        ("awaiting_approval", _FILL_AWAITING),
        ("skipped", _FILL_SKIPPED),
    ]
    for i, (label, fill) in enumerate(entries, start=1):
        label_cell = ws.cell(row=legend_start + i, column=1, value=label)
        # Colour the label cell the same as the status fill so the legend is
        # self-describing even when conditional formatting isn't honoured.
        label_cell.fill = fill
    return legend_start + len(entries)


# -- Public writer ----------------------------------------------------------------------


def write_populated_log(
    plan: MrdrPlan,
    input_bytes: bytes,
    task_states: Mapping[str, TaskRow],
    output_target: io.BytesIO | str,
) -> None:
    """Render the populated-log xlsx to ``output_target`` (BytesIO or path).

    Args:
        plan: Parsed MRDR plan — source of truth for the data rows.
        input_bytes: The original plan xlsx bytes. Sheets 1 and 2 are preserved
            verbatim from this workbook. Sheet 3 is rewritten.
        task_states: Map of ``{stage}#{sno:04d}`` → ``TaskRow`` execution state.
            Tasks without an entry get empty execution columns (partial-state
            handling per S07/T1 AC4).
        output_target: Either a ``BytesIO`` or a filesystem path. The workbook
            is saved in-place.
    """
    wb = load_workbook(filename=io.BytesIO(input_bytes))

    # Locate or create the third sheet. The parser already recorded the
    # task-sheet name for sheets 1 and 2; we want sheet 3 as the populated-log
    # sheet. If the input has only 2 sheets we create a new one.
    sheet_names_in_wb = wb.sheetnames
    if len(sheet_names_in_wb) >= 3:
        log_sheet_name = sheet_names_in_wb[2]
        log_ws = wb[log_sheet_name]
        # Clear existing rows to rewrite.
        log_ws.delete_rows(1, log_ws.max_row)
    else:
        log_ws = wb.create_sheet(title=LOG_SHEET_NAME, index=2)

    # Rewrite.
    _write_header_row(log_ws)
    last_data_row = _write_data_rows(log_ws, plan, task_states)
    _apply_status_formatting(log_ws, last_data_row)
    _write_legend(log_ws, last_data_row)

    if isinstance(output_target, (str, bytes)):
        wb.save(output_target)
    else:
        wb.save(output_target)


__all__ = [
    "HEADERS",
    "LOG_SHEET_NAME",
    "STATUS_COL_IDX",
    "write_populated_log",
]
