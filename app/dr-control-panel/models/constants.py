"""Constants for the DR Control Panel.

With the coordinator agent, workflow steps are no longer hardcoded —
they come dynamically from the MRDR plan. These constants provide
display metadata for the UI (agent colors, status mappings).
"""

# Agent display metadata for UI rendering (color-coded badges)
AGENT_COLORS: dict[str, str] = {
    "readiness": "blue",
    "code": "purple",
    "infra": "orange",
    "validation": "green",
    "coordination": "gray",
    "approval": "red",
}

# Map coordinator statuses to UI badge classes
EXECUTION_STATUS_BADGE: dict[str, str] = {
    "pending": "",
    "running": "warn",
    "awaiting_approval": "warn",
    "done": "pass",
    "failed": "fail",
    "aborted": "fail",
}

TASK_STATUS_BADGE: dict[str, str] = {
    "not_started": "",
    "running": "warn",
    "running_external": "warn",
    "done": "pass",
    "failed": "fail",
    "skipped": "",
    "awaiting_approval": "warn",
}

# Human-readable status display
TASK_STATUS_DISPLAY: dict[str, str] = {
    "not_started": "Pending",
    "running": "In Progress",
    "running_external": "Running (External)",
    "done": "Completed",
    "failed": "Failed",
    "skipped": "Skipped",
    "awaiting_approval": "Awaiting Approval",
}

EXECUTION_STATUS_DISPLAY: dict[str, str] = {
    "pending": "Pending",
    "running": "In Progress",
    "awaiting_approval": "Awaiting Approval",
    "done": "Completed",
    "failed": "Failed",
    "aborted": "Aborted",
}
