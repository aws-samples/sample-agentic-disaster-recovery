"""Trace service for retrieving agent execution traces.

Fetches trace data from the AgentCore Observability API (or DynamoDB trace
records) and provides grouped, chronologically sorted trace entries for
display in the control panel trace panel.
"""

import logging
from collections import defaultdict
from typing import Optional

import aioboto3
import httpx

from config import get_settings
from models.reports import TraceEntry, TraceGroup

logger = logging.getLogger(__name__)

# DynamoDB table name for trace records (fallback storage)
_TRACE_TABLE_NAME = "dr-workflow-traces"


class TraceService:
    """Retrieves and organizes agent execution traces for a workflow.

    Communicates with the AgentCore Observability API to fetch trace data,
    then groups entries by agent and sorts them chronologically within each
    group. Falls back to DynamoDB trace records if the Observability API
    is unavailable.

    Uses httpx for async HTTP operations against the Observability API
    and aioboto3 for DynamoDB fallback reads.
    """

    def __init__(self) -> None:
        settings = get_settings()
        self._agent_endpoint = settings.AGENT_ENDPOINT
        self._region = settings.REGION
        self._timeout = settings.REQUEST_TIMEOUT
        self._session = aioboto3.Session()

    async def get_traces(self, workflow_id: str) -> list[TraceGroup]:
        """Get agent traces grouped by agent for a workflow.

        Fetches all trace entries associated with the given workflow_id,
        partitions them by agent name, and sorts entries within each group
        by timestamp ascending (chronological order).

        Args:
            workflow_id: The workflow to retrieve traces for.

        Returns:
            A list of TraceGroup objects, one per agent that has trace entries.
            Groups are ordered by the earliest timestamp in each group.

        Raises:
            TraceServiceError: If the trace data cannot be retrieved from
                either the Observability API or DynamoDB.
        """
        logger.info(
            "Fetching traces for workflow",
            extra={"workflow_id": workflow_id, "action": "get_traces"},
        )

        entries = await self._fetch_trace_entries(workflow_id)
        return self._group_and_sort(entries)

    async def get_trace_detail(self, trace_id: str) -> TraceEntry:
        """Fetch a single trace entry with full input/output details.

        Retrieves the complete trace record including the full input_params
        and output_result payloads which may be truncated in list views.

        Args:
            trace_id: The unique identifier of the trace entry.

        Returns:
            A fully populated TraceEntry with complete input/output data.

        Raises:
            TraceNotFoundError: If no trace entry exists with the given ID.
            TraceServiceError: If the trace data cannot be retrieved.
        """
        logger.info(
            "Fetching trace detail",
            extra={"trace_id": trace_id, "action": "get_trace_detail"},
        )

        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.get(
                    f"{self._agent_endpoint}/observability/traces/{trace_id}",
                )
                response.raise_for_status()

            data = response.json()
            return TraceEntry.model_validate(data)

        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404:
                logger.warning(
                    "Trace entry not found",
                    extra={"trace_id": trace_id, "action": "get_trace_detail"},
                )
                raise TraceNotFoundError(
                    f"Trace entry not found: {trace_id}"
                ) from e
            logger.error(
                "Observability API error fetching trace",
                extra={
                    "trace_id": trace_id,
                    "action": "get_trace_detail",
                    "status_code": e.response.status_code,
                    "error_type": "HTTPStatusError",
                },
            )
            raise TraceServiceError(
                f"Failed to fetch trace detail: HTTP {e.response.status_code}"
            ) from e

        except httpx.TimeoutException as e:
            logger.error(
                "Timeout fetching trace detail",
                extra={
                    "trace_id": trace_id,
                    "action": "get_trace_detail",
                    "timeout": self._timeout,
                    "error_type": "TimeoutException",
                },
            )
            raise TraceServiceError(
                f"Timeout fetching trace detail after {self._timeout}s"
            ) from e

        except httpx.ConnectError as e:
            logger.error(
                "Cannot connect to Observability API for trace",
                extra={
                    "trace_id": trace_id,
                    "action": "get_trace_detail",
                    "error_type": "ConnectError",
                },
            )
            raise TraceServiceError(
                "Cannot connect to Observability API"
            ) from e

        except Exception as e:
            logger.error(
                "Unexpected error fetching trace",
                extra={
                    "trace_id": trace_id,
                    "action": "get_trace_detail",
                    "error": str(e),
                    "error_type": type(e).__name__,
                },
            )
            raise TraceServiceError(
                f"Unexpected error fetching trace detail: {str(e)}"
            ) from e

    async def _fetch_trace_entries(self, workflow_id: str) -> list[TraceEntry]:
        """Fetch raw trace entries, trying the Observability API first with DynamoDB fallback.

        Calls the AgentCore Observability API endpoint to retrieve all trace
        entries for the given workflow. If the API is unavailable (connection
        error, timeout, or server error), falls back to reading trace records
        directly from the DynamoDB traces table.

        Args:
            workflow_id: The workflow to fetch traces for.

        Returns:
            A flat list of TraceEntry objects (unordered).

        Raises:
            TraceServiceError: If both the API and DynamoDB fallback fail.
        """
        try:
            return await self._fetch_from_observability_api(workflow_id)
        except TraceServiceError:
            logger.info(
                "Observability API unavailable, falling back to DynamoDB",
                extra={"workflow_id": workflow_id, "action": "get_traces"},
            )
            return await self._fetch_from_dynamodb(workflow_id)

    async def _fetch_from_observability_api(self, workflow_id: str) -> list[TraceEntry]:
        """Fetch trace entries from the AgentCore Observability API.

        Handles pagination if the API returns paginated results.

        Args:
            workflow_id: The workflow to fetch traces for.

        Returns:
            A flat list of TraceEntry objects.

        Raises:
            TraceServiceError: If the API call fails.
        """
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                response = await client.get(
                    f"{self._agent_endpoint}/observability/traces",
                    params={"workflow_id": workflow_id},
                )
                response.raise_for_status()

            data = response.json()

            # The API may return entries directly as a list or nested under a key
            entries_data = data if isinstance(data, list) else data.get("entries", [])

            return [TraceEntry.model_validate(entry) for entry in entries_data]

        except httpx.HTTPStatusError as e:
            logger.error(
                "Observability API error for workflow",
                extra={
                    "workflow_id": workflow_id,
                    "action": "get_traces",
                    "status_code": e.response.status_code,
                    "error_type": "HTTPStatusError",
                },
            )
            raise TraceServiceError(
                f"Failed to fetch traces: HTTP {e.response.status_code}"
            ) from e

        except httpx.TimeoutException as e:
            logger.error(
                "Timeout fetching traces for workflow",
                extra={
                    "workflow_id": workflow_id,
                    "action": "get_traces",
                    "timeout": self._timeout,
                    "error_type": "TimeoutException",
                },
            )
            raise TraceServiceError(
                f"Timeout fetching traces after {self._timeout}s"
            ) from e

        except httpx.ConnectError as e:
            logger.error(
                "Cannot connect to Observability API for workflow",
                extra={
                    "workflow_id": workflow_id,
                    "action": "get_traces",
                    "error_type": "ConnectError",
                },
            )
            raise TraceServiceError(
                "Cannot connect to Observability API"
            ) from e

        except Exception as e:
            logger.error(
                "Unexpected error fetching traces for workflow",
                extra={
                    "workflow_id": workflow_id,
                    "action": "get_traces",
                    "error": str(e),
                    "error_type": type(e).__name__,
                },
            )
            raise TraceServiceError(
                f"Unexpected error fetching traces: {str(e)}"
            ) from e

    async def _fetch_from_dynamodb(self, workflow_id: str) -> list[TraceEntry]:
        """Fetch trace entries from DynamoDB trace records (fallback).

        Queries the traces table using workflow_id as the partition key.
        Records are stored with workflow_id as PK and trace_id as SK.

        Args:
            workflow_id: The workflow to fetch traces for.

        Returns:
            A flat list of TraceEntry objects.

        Raises:
            TraceServiceError: If the DynamoDB query fails.
        """
        try:
            async with self._session.resource(
                "dynamodb", region_name=self._region
            ) as dynamodb:
                table = await dynamodb.Table(_TRACE_TABLE_NAME)
                items: list[dict] = []

                response = await table.query(
                    KeyConditionExpression="workflow_id = :wf_id",
                    ExpressionAttributeValues={":wf_id": workflow_id},
                )
                items.extend(response.get("Items", []))

                # Handle pagination
                while "LastEvaluatedKey" in response:
                    response = await table.query(
                        KeyConditionExpression="workflow_id = :wf_id",
                        ExpressionAttributeValues={":wf_id": workflow_id},
                        ExclusiveStartKey=response["LastEvaluatedKey"],
                    )
                    items.extend(response.get("Items", []))

            return [TraceEntry.model_validate(item) for item in items]

        except Exception as e:
            logger.error(
                "DynamoDB fallback failed for workflow",
                extra={
                    "workflow_id": workflow_id,
                    "action": "get_traces",
                    "error": str(e),
                    "error_type": type(e).__name__,
                },
            )
            raise TraceServiceError(
                f"Failed to fetch traces from DynamoDB: {str(e)}"
            ) from e

    @staticmethod
    def _group_and_sort(entries: list[TraceEntry]) -> list[TraceGroup]:
        """Group trace entries by agent and sort chronologically.

        Partitions entries by their agent field, sorts entries within each
        group by timestamp ascending, and orders the groups themselves by
        the earliest timestamp in each group.

        Args:
            entries: Flat list of trace entries to organize.

        Returns:
            List of TraceGroup objects sorted by earliest entry timestamp.
        """
        if not entries:
            return []

        # Group entries by agent
        groups: dict[str, list[TraceEntry]] = defaultdict(list)
        for entry in entries:
            groups[entry.agent].append(entry)

        # Sort entries within each group by timestamp ascending
        trace_groups = []
        for agent, agent_entries in groups.items():
            sorted_entries = sorted(agent_entries, key=lambda e: e.timestamp)
            trace_groups.append(
                TraceGroup(agent=agent, entries=sorted_entries)
            )

        # Sort groups by earliest timestamp in each group
        trace_groups.sort(key=lambda g: g.entries[0].timestamp)

        return trace_groups


class TraceServiceError(Exception):
    """Raised when trace data cannot be retrieved."""

    pass


class TraceNotFoundError(Exception):
    """Raised when a specific trace entry is not found."""

    pass
