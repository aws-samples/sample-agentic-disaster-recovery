# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""MRDR xlsx plan parser.

Parses the MRDR workbook's task-list sheet into typed ``MrdrTask`` instances
inside an ``MrdrPlan`` container.

See `.agents/planning/coordinator-agent/v1-archive/research/mrdr-excel-schema.md`
for the authoritative schema. Relevant points:

- The workbook has three sheets; only the task-list sheet is mandatory for
  ingest (typically named ``MRDRPRODPlan``). Other sheets are tolerated.
- Tasks fall into three stages (Pre-requisite, MRDR, MRDR-Failback) separated
  by blank rows. The ``Stage`` cell is merged across all rows of a given stage,
  so the parser must propagate the stage label down.
- Four scenario Y/N columns drive the filter: ``Migration``,
  ``Initial MRDR Test``, ``Annual DR Test``, ``DR Event``. Non-Y/N values must
  raise ``ValueError`` so operators spot data-entry mistakes fast.
- Placeholders ``<app name>``, ``<business unit>``, ``<sub-app>`` appear in
  ``Work item`` text — they are resolved later by the task router (S03).

This module provides:

- ``parse_mrdr_xlsx_bytes(data)`` — pure-bytes API (S02/T1).
- ``parse_mrdr_xlsx(s3_uri, s3_client=None)`` — S3 URI wrapper (S02/T2).
"""

from __future__ import annotations

import io
from datetime import date, datetime
from typing import Any, Literal

import openpyxl
from openpyxl.cell.cell import MergedCell
from pydantic import BaseModel, ConfigDict, Field

# -- Constants --------------------------------------------------------------------------

TASK_SHEET_CANDIDATES: tuple[str, ...] = (
    "MRDRPRODPlan",
    "MRDR Plan",
    "MRDRPlan",
    "Plan",
)
"""Sheet names to try, in order, when locating the task list.

The authoritative name in the standard template is ``MRDRPRODPlan`` but we tolerate
common variants so the parser is useful during template evolution.
"""

SCENARIO_COLUMN_HEADERS: tuple[str, ...] = (
    "Migration",
    "Initial MRDR Test",
    "Annual DR Test",
    "DR Event",
)
"""Scenario flag column headers in display order. Matches the four values of
``app.coordination_agent.payload.Scenario`` after normalisation."""

Stage = Literal["Pre-requisite", "MRDR", "MRDR-Failback"]


# -- Public models ----------------------------------------------------------------------


class MrdrTask(BaseModel):
    """A single row from the task-list sheet."""

    model_config = ConfigDict(extra="forbid")

    stage: str = Field(..., min_length=1, description="Pre-requisite | MRDR | MRDR-Failback.")
    sno: int = Field(..., ge=1, description="Per-stage sequence number.")
    work_item_raw: str = Field(
        ...,
        min_length=1,
        description="Work-item text verbatim (preserves embedded newlines for LLM context).",
    )
    team_responsible_raw: str | None = Field(
        default=None, description="Team label verbatim (may be None for blank cells)."
    )
    scenario_flags: dict[str, bool] = Field(
        ...,
        description=(
            "Map of scenario column header → Y/N parsed to bool. Keys are the four "
            "``SCENARIO_COLUMN_HEADERS`` values."
        ),
    )
    planned_start: datetime | None = Field(
        default=None, description="Planned start datetime (None if cell was empty)."
    )
    planned_end: datetime | None = Field(
        default=None, description="Planned end datetime (None if cell was empty)."
    )
    tags_raw: str | None = Field(
        default=None, description="Tags cell verbatim, used for multi-sub-app plans."
    )


class MrdrPlan(BaseModel):
    """A parsed MRDR workbook — container of ``MrdrTask`` instances."""

    model_config = ConfigDict(extra="forbid")

    sheet_names: list[str] = Field(
        ..., description="All sheet names present in the workbook (observability)."
    )
    task_sheet_name: str = Field(..., description="Name of the sheet we parsed tasks from.")
    tasks: list[MrdrTask] = Field(default_factory=list)

    def count_by_stage(self) -> dict[str, int]:
        """Return a ``{stage: count}`` mapping for quick summaries."""
        counts: dict[str, int] = {}
        for task in self.tasks:
            counts[task.stage] = counts.get(task.stage, 0) + 1
        return counts


# -- Helpers ----------------------------------------------------------------------------


def _locate_task_sheet(workbook: Any) -> str:
    """Return the name of the first task-list sheet found, or raise ``ValueError``."""
    sheet_names_lower = {name.lower(): name for name in workbook.sheetnames}
    for candidate in TASK_SHEET_CANDIDATES:
        if candidate.lower() in sheet_names_lower:
            return sheet_names_lower[candidate.lower()]
    raise ValueError(
        f"workbook lacks a recognised task-list sheet. "
        f"Expected one of {list(TASK_SHEET_CANDIDATES)}; got {workbook.sheetnames}",
    )


def _coerce_scenario(value: Any, row: int, col_name: str) -> bool:
    """Strictly parse a Y/N cell into a bool, raising on anything else.

    Accepts: ``Y``, ``N`` (case-insensitive, with surrounding whitespace).
    Rejects everything else — including empty cells, because the authoritative
    template always populates these columns. A blank Migration/DR-Event flag is
    almost always a data-entry error.
    """
    if value is None:
        raise ValueError(
            f"row {row} col {col_name!r}: scenario flag is empty; expected Y or N",
        )
    text = str(value).strip().upper()
    if text == "Y":
        return True
    if text == "N":
        return False
    raise ValueError(
        f"row {row} col {col_name!r}: scenario flag {value!r} is not Y or N",
    )


def _unwrap_merged(sheet: Any, cell: Any) -> Any:
    """Return the value of ``cell``, resolving merged-cell inheritance.

    openpyxl leaves ``MergedCell`` placeholders with ``value=None`` for every
    cell but the top-left of a merged range. To get the "intended" value we
    walk the sheet's merged-ranges list and return the top-left cell's value.
    """
    if not isinstance(cell, MergedCell):
        return cell.value
    for merged_range in sheet.merged_cells.ranges:
        if (cell.row, cell.column) in merged_range.cells:
            top_left = sheet.cell(row=merged_range.min_row, column=merged_range.min_col)
            return top_left.value
    return None


def _normalize_stage(value: str) -> str:
    """Normalize whitespace around hyphens in stage labels.

    Spreadsheets often contain `'MRDR - Failback'` with spaces around the
    hyphen; strip leading/trailing whitespace and collapse those inner
    spaces so the value matches the ``Stage`` literal union.
    """
    import re  # noqa: PLC0415
    stripped = value.strip()
    # Collapse whitespace around hyphens: "MRDR - Failback" -> "MRDR-Failback".
    return re.sub(r"\s*-\s*", "-", stripped)


def _parse_datetime(value: Any) -> datetime | None:
    """Return a ``datetime`` for datetime cells, or ``None`` for empty cells.

    openpyxl auto-parses date-typed cells into ``datetime``. Strings or other
    types surface as None for now — S02/T1 keeps this strict-ish; the broader
    heuristic is deferred to operational feedback.
    """
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, datetime.min.time())
    return None


def _build_scenario_flags(sheet: Any, header_row: int, row_idx: int, scenario_cols: dict[str, int]) -> dict[str, bool]:
    flags: dict[str, bool] = {}
    for header, col_idx in scenario_cols.items():
        cell = sheet.cell(row=row_idx, column=col_idx)
        flags[header] = _coerce_scenario(cell.value, row=row_idx, col_name=header)
    _ = header_row  # header_row unused beyond signalling "scenario_cols came from here"
    return flags


def _locate_header(sheet: Any) -> tuple[int, dict[str, int]]:
    """Find the header row and return ``(header_row, {column_name: column_idx})``.

    Scans the first 20 rows for a row that contains a ``Sno`` cell plus at least
    two of the scenario headers. This lets us tolerate title rows above the
    actual header.
    """
    max_search_rows = min(sheet.max_row, 20)
    required_headers = {"Sno", "Stage", "Work item"}
    for row_idx in range(1, max_search_rows + 1):
        row_values = {
            str(sheet.cell(row=row_idx, column=col).value or "").strip(): col
            for col in range(1, sheet.max_column + 1)
            if sheet.cell(row=row_idx, column=col).value is not None
        }
        if required_headers.issubset(row_values.keys()):
            return row_idx, row_values
    raise ValueError(
        f"could not locate a header row in the task sheet. Expected headers "
        f"{sorted(required_headers)} in the first {max_search_rows} rows.",
    )


# -- Public API -------------------------------------------------------------------------


def parse_mrdr_xlsx_bytes(data: bytes) -> MrdrPlan:
    """Parse an MRDR workbook from raw bytes.

    Raises:
        ValueError: when the task-list sheet cannot be located, the header row
            cannot be found, or any scenario cell contains a non-Y/N value.
    """
    workbook = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=False)
    sheet_name = _locate_task_sheet(workbook)
    sheet = workbook[sheet_name]

    header_row, headers = _locate_header(sheet)

    if "Sno" not in headers or "Stage" not in headers or "Work item" not in headers:
        raise ValueError(
            f"task sheet {sheet_name!r} is missing required columns "
            f"(Sno, Stage, Work item). Got headers: {sorted(headers.keys())}",
        )

    scenario_cols = {h: headers[h] for h in SCENARIO_COLUMN_HEADERS if h in headers}
    if len(scenario_cols) < len(SCENARIO_COLUMN_HEADERS):
        missing = set(SCENARIO_COLUMN_HEADERS) - set(scenario_cols.keys())
        raise ValueError(
            f"task sheet {sheet_name!r} is missing scenario columns {sorted(missing)}",
        )

    work_item_col = headers["Work item"]
    sno_col = headers["Sno"]
    stage_col = headers["Stage"]
    team_col = headers.get("Team Responsible")
    tags_col = headers.get("tags") or headers.get("Tags")
    planned_start_col = headers.get("Planned Start date and time in CET") or headers.get(
        "Planned Start",
    )
    planned_end_col = headers.get("Planned End date and time in CET") or headers.get(
        "Planned End",
    )

    tasks: list[MrdrTask] = []
    for row_idx in range(header_row + 1, sheet.max_row + 1):
        sno_value = _unwrap_merged(sheet, sheet.cell(row=row_idx, column=sno_col))
        work_item_value = _unwrap_merged(sheet, sheet.cell(row=row_idx, column=work_item_col))

        # Skip blank rows (empty Sno AND empty Work item).
        if sno_value in (None, "") and (work_item_value is None or str(work_item_value).strip() == ""):
            continue

        # If only Sno is set but Work item empty, treat as blank separator.
        if work_item_value is None or str(work_item_value).strip() == "":
            continue

        stage_value = _unwrap_merged(sheet, sheet.cell(row=row_idx, column=stage_col))
        if stage_value is None or str(stage_value).strip() == "":
            raise ValueError(
                f"row {row_idx}: Stage cell is empty. Expected merged-cell propagation "
                f"to provide a stage label (Pre-requisite | MRDR | MRDR-Failback).",
            )

        try:
            sno_int = int(sno_value) if sno_value is not None else 0
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"row {row_idx}: Sno value {sno_value!r} is not an integer",
            ) from exc

        if sno_int < 1:
            raise ValueError(
                f"row {row_idx}: Sno must be >= 1; got {sno_int}",
            )

        flags = _build_scenario_flags(sheet, header_row, row_idx, scenario_cols)

        team_value: Any = None
        if team_col is not None:
            team_value = _unwrap_merged(sheet, sheet.cell(row=row_idx, column=team_col))

        tags_value: Any = None
        if tags_col is not None:
            tags_value = _unwrap_merged(sheet, sheet.cell(row=row_idx, column=tags_col))

        planned_start = None
        if planned_start_col is not None:
            planned_start = _parse_datetime(
                _unwrap_merged(sheet, sheet.cell(row=row_idx, column=planned_start_col)),
            )

        planned_end = None
        if planned_end_col is not None:
            planned_end = _parse_datetime(
                _unwrap_merged(sheet, sheet.cell(row=row_idx, column=planned_end_col)),
            )

        tasks.append(
            MrdrTask(
                stage=_normalize_stage(str(stage_value)),
                sno=sno_int,
                work_item_raw=str(work_item_value),
                team_responsible_raw=(
                    str(team_value) if team_value is not None and str(team_value) != "" else None
                ),
                scenario_flags=flags,
                planned_start=planned_start,
                planned_end=planned_end,
                tags_raw=(
                    str(tags_value) if tags_value is not None and str(tags_value) != "" else None
                ),
            ),
        )

    return MrdrPlan(
        sheet_names=list(workbook.sheetnames),
        task_sheet_name=sheet_name,
        tasks=tasks,
    )


def parse_mrdr_xlsx(s3_uri: str, s3_client: Any = None) -> MrdrPlan:
    """Download an MRDR workbook from S3 and parse it.

    Args:
        s3_uri: URI of the form ``s3://bucket/key``. Non-``s3://`` URIs raise
            ``ValueError`` immediately (no network call made).
        s3_client: Optional boto3 S3 client. When ``None``, a default client is
            created with the caller's ambient credentials/region.

    Returns:
        ``MrdrPlan`` with the parsed tasks.

    Raises:
        ValueError: non-``s3://`` URI (or any ``parse_mrdr_xlsx_bytes`` error).
        FileNotFoundError: the key does not exist (``NoSuchKey``).
        PermissionError: the caller is not authorised to read the object
            (``AccessDenied``).
    """
    import boto3  # noqa: PLC0415
    from botocore.exceptions import ClientError  # noqa: PLC0415

    if not s3_uri.startswith("s3://"):
        raise ValueError(
            f"invalid S3 URI {s3_uri!r}: must start with 's3://'",
        )

    without_scheme = s3_uri[len("s3://") :]
    if "/" not in without_scheme:
        raise ValueError(
            f"invalid S3 URI {s3_uri!r}: missing key (expected s3://bucket/key)",
        )
    bucket, _, key = without_scheme.partition("/")
    if not bucket or not key:
        raise ValueError(
            f"invalid S3 URI {s3_uri!r}: empty bucket or key",
        )

    client = s3_client if s3_client is not None else boto3.client("s3")
    try:
        response = client.get_object(Bucket=bucket, Key=key)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in ("NoSuchKey", "404", "NoSuchBucket"):
            raise FileNotFoundError(f"{s3_uri}: key not found") from exc
        if code in ("AccessDenied", "403"):
            raise PermissionError(f"{s3_uri}: access denied") from exc
        raise

    body: bytes = response["Body"].read()
    return parse_mrdr_xlsx_bytes(body)


__all__ = [
    "MrdrPlan",
    "MrdrTask",
    "SCENARIO_COLUMN_HEADERS",
    "Stage",
    "TASK_SHEET_CANDIDATES",
    "parse_mrdr_xlsx",
    "parse_mrdr_xlsx_bytes",
]
