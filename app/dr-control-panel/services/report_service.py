"""Report service for generating post-DR execution reports.

Reads the full workflow state from DynamoDB and compiles a comprehensive
Markdown report covering the workflow timeline, approval decisions,
readiness and validation summaries.
"""

import logging
from datetime import datetime, timezone
from typing import Optional

from models.reports import ReadinessReport, ValidationReport
from models.workflow import WorkflowView, TaskRow
from services.dynamo_service import DynamoService

logger = logging.getLogger(__name__)


class ReportService:
    """Generates post-DR execution reports from workflow state."""

    def __init__(self, dynamo_service: DynamoService) -> None:
        self._dynamo_service = dynamo_service

    async def generate_dr_report(self, workflow_id: str) -> str:
        """Generate a Markdown DR report for the given workflow.

        Raises:
            ValueError: If the workflow is not found.
            ReportGenerationError: If report generation fails.
        """
        logger.info("Generating DR report", extra={"workflow_id": workflow_id})

        try:
            state = await self._dynamo_service.get_workflow_state(workflow_id)
        except ValueError:
            raise
        except Exception as e:
            raise ReportGenerationError(f"Failed to read workflow state: {e}") from e

        try:
            report = self._compile_report(state)
        except Exception as e:
            raise ReportGenerationError(f"Failed to compile report: {e}") from e

        return report

    def _compile_report(self, state: WorkflowView) -> str:
        """Compile the full Markdown report from workflow state."""
        sections = [
            self._render_header(state),
            self._render_overview(state),
            self._render_timeline(state),
            self._render_readiness_summary(state),
            self._render_validation_summary(state),
            self._render_footer(state),
        ]
        return "\n".join(sections)

    def _render_header(self, state: WorkflowView) -> str:
        """Render the report title and header."""
        scenario_display = state.scenario.replace("_", " ").title()
        return (
            f"# DR {scenario_display} Report\n\n"
            f"**Execution ID:** {state.workflow_id}\n"
        )

    def _render_overview(self, state: WorkflowView) -> str:
        """Render the workflow overview section."""
        created = self._format_timestamp(state.created_at) if state.created_at else "—"
        status_display = state.status.replace("_", " ").title()

        lines = [
            "## Overview\n",
            "| Field | Value |",
            "| --- | --- |",
            f"| **Scenario** | {state.scenario} |",
            f"| **Application ID** | {state.app_id} |",
            f"| **Target Region** | {state.target_region} |",
            f"| **Status** | {status_display} |",
            f"| **Triggered By** | {state.triggered_by} |",
            f"| **Started At** | {created} |",
            f"| **Total Duration** | {self._format_duration(state.elapsed_time())} |",
            "",
        ]
        return "\n".join(lines)

    def _render_timeline(self, state: WorkflowView) -> str:
        """Render the task-by-task timeline section."""
        lines = [
            "## Task Timeline\n",
            "| # | Task | Agent | Stage | Status | Started | Completed | Duration |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]

        for idx, task in enumerate(state.steps, start=1):
            started = task.started_at[:19].replace("T", " ") if task.started_at else "—"
            completed = task.ended_at[:19].replace("T", " ") if task.ended_at else "—"
            elapsed = task.elapsed_time()
            duration = self._format_duration(elapsed) if elapsed is not None else "—"
            status_icon = self._status_icon(task.status)

            lines.append(
                f"| {idx} | {task.display_name} | {task.agent} | {task.stage} | "
                f"{status_icon} {task.status} | {started} | {completed} | {duration} |"
            )

        # Add error details for failed tasks
        failed_tasks = [t for t in state.steps if t.status == "failed" and t.error]
        if failed_tasks:
            lines.append("")
            lines.append("### Task Errors\n")
            for task in failed_tasks:
                error_msg = task.error.get("message", str(task.error)) if isinstance(task.error, dict) else str(task.error)
                lines.append(f"- **{task.display_name}** (#{task.sno}): {error_msg}")

        lines.append("")
        return "\n".join(lines)

    def _render_readiness_summary(self, state: WorkflowView) -> str:
        """Render the readiness report summary section."""
        if not state.readiness_report:
            return "## Readiness Report Summary\n\nNo readiness report available.\n"

        try:
            report = ReadinessReport.model_validate(state.readiness_report)
        except Exception:
            return "## Readiness Report Summary\n\nReadiness report data could not be parsed.\n"

        status_icon = "✅" if report.status == "PASS" else "❌"
        lines = [
            "## Readiness Report Summary\n",
            f"**Overall Status:** {status_icon} {report.status}\n",
            f"**Summary:** {report.summary}\n",
            "| Check | Service | Status | Detail |",
            "| --- | --- | --- | --- |",
        ]

        for check in report.checks:
            check_icon = "✅" if check.status == "PASS" else "❌" if check.status == "FAIL" else "⚠️"
            lines.append(
                f"| {check.name} | {check.service} | {check_icon} {check.status} | {check.detail} |"
            )

        lines.append("")
        return "\n".join(lines)

    def _render_validation_summary(self, state: WorkflowView) -> str:
        """Render the validation report summary section."""
        if not state.validation_report:
            return "## Validation Report Summary\n\nNo validation report available.\n"

        try:
            report = ValidationReport.model_validate(state.validation_report)
        except Exception:
            return "## Validation Report Summary\n\nValidation report data could not be parsed.\n"

        status_icon = "✅" if report.status == "PASS" else "❌"
        lines = [
            "## Validation Report Summary\n",
            f"**Overall Status:** {status_icon} {report.status}\n",
            f"**Summary:** {report.summary}\n",
            "| Check | Category | Status | Detail |",
            "| --- | --- | --- | --- |",
        ]

        for check in report.checks:
            check_icon = "✅" if check.status == "PASS" else "❌"
            lines.append(
                f"| {check.name} | {check.category} | {check_icon} {check.status} | {check.detail} |"
            )

        lines.append("")
        return "\n".join(lines)

    def _render_footer(self, state: WorkflowView) -> str:
        """Render the report footer."""
        now = datetime.now(timezone.utc)
        return (
            "---\n\n"
            f"*Report generated at {self._format_timestamp(now)} "
            f"for execution `{state.workflow_id}`*\n"
        )

    @staticmethod
    def _format_timestamp(ts: Optional[datetime]) -> str:
        if ts is None:
            return "—"
        return ts.strftime("%Y-%m-%d %H:%M:%S UTC")

    @staticmethod
    def _format_duration(seconds: Optional[float]) -> str:
        if seconds is None:
            return "—"
        seconds = int(seconds)
        if seconds < 60:
            return f"{seconds}s"
        minutes = seconds // 60
        remaining = seconds % 60
        if minutes < 60:
            return f"{minutes}m {remaining}s"
        hours = minutes // 60
        remaining_minutes = minutes % 60
        return f"{hours}h {remaining_minutes}m {remaining}s"

    @staticmethod
    def _status_icon(status: str) -> str:
        icons = {
            "not_started": "⏳",
            "running": "🔄",
            "running_external": "🔄",
            "done": "✅",
            "failed": "❌",
            "awaiting_approval": "🔒",
            "skipped": "⏭️",
        }
        return icons.get(status, "❓")


class ReportGenerationError(Exception):
    """Raised when DR report generation fails."""
    pass
