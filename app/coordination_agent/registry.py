# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Application Registry reader for the coordinator.

At ``start_dr`` the caller passes only ``app_id``. The coordinator enriches the
full :class:`~app.coordination_agent.payload.AppRegistry` by reading the
application's row from the ``dr-application-registry`` DynamoDB table (the same
table the control-panel onboarding flow writes to). This keeps the registry the
single source of truth and keeps the invocation payload minimal.

The DDB item carries control-panel-only fields (``current_state``,
``last_failover``, ``created_at``) that the coordinator does not need; we project
only the registry subset into :class:`AppRegistry`.
"""

from __future__ import annotations

import os
from decimal import Decimal
from typing import Any

from app.coordination_agent.payload import AppRegistry

# Registry attributes the coordinator projects into AppRegistry. Any other
# attribute on the DDB item (control-panel metadata, legacy fields) is ignored.
_REGISTRY_FIELDS = (
    "app_id",
    "business_unit",
    "sub_app",
    "primary_region",
    "dr_region",
    "rpo_hours",
    "approval_contacts",
    "git",
    "iac",
)


def registry_table_name() -> str:
    """Return the registry table name from the environment.

    Prefers ``DDB_REGISTRY_TABLE`` (consistent with the coordinator's other DDB
    table env vars); falls back to the control-panel ``REGISTRY_TABLE_NAME``.
    """
    name = os.environ.get("DDB_REGISTRY_TABLE") or os.environ.get("REGISTRY_TABLE_NAME")
    if not name:
        raise RuntimeError(
            "Registry table name not configured: set DDB_REGISTRY_TABLE "
            "(or REGISTRY_TABLE_NAME)."
        )
    return name


class AppNotRegisteredError(KeyError):
    """Raised when no registry row exists for the requested ``app_id``."""


def _coerce(value: Any) -> Any:
    """Convert DDB ``Decimal`` scalars back to int/float recursively.

    boto3's resource API returns numbers as ``Decimal``; AppRegistry expects
    native ints (e.g. ``rpo_hours``). Integral Decimals become ``int``.
    """
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _coerce(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_coerce(v) for v in value]
    return value


class RegistryStore:
    """Read-only accessor for the application registry table."""

    def __init__(
        self,
        region: str,
        table_name: str | None = None,
        ddb_resource: Any = None,
    ) -> None:
        import boto3  # noqa: PLC0415

        self._region = region
        self._table_name = table_name or registry_table_name()
        self._ddb = (
            ddb_resource
            if ddb_resource is not None
            else boto3.resource("dynamodb", region_name=region)
        )
        self._table = self._ddb.Table(self._table_name)

    def get_app_registry(self, app_id: str) -> AppRegistry:
        """Fetch and validate the registry entry for ``app_id``.

        Raises:
            AppNotRegisteredError: if no row exists for ``app_id``.
            pydantic.ValidationError: if the stored row is missing required
                registry fields (e.g. a row written under the legacy flat schema).
        """
        response = self._table.get_item(Key={"app_id": app_id})
        item = response.get("Item")
        if not item:
            raise AppNotRegisteredError(
                f"No registry entry for app_id={app_id!r} in table "
                f"{self._table_name!r}."
            )
        projected = {k: _coerce(item[k]) for k in _REGISTRY_FIELDS if k in item}
        return AppRegistry.model_validate(projected)


__all__ = ["AppNotRegisteredError", "RegistryStore", "registry_table_name"]
