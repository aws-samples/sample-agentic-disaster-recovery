# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Unit tests for the S3 reader wrapper around ``parse_mrdr_xlsx_bytes``.

Uses moto to provide an in-process S3 mock so the tests never touch real AWS.
"""

from __future__ import annotations

import io

import boto3
import pytest
from moto import mock_aws
from openpyxl import Workbook

from app.coordination_agent.mrdr_parser import (
    MrdrPlan,
    parse_mrdr_xlsx,
    parse_mrdr_xlsx_bytes,
)

# Reuse the synthetic-workbook helpers from the sibling test file.
from .test_mrdr_parser import _new_workbook, _populate_row, _workbook_to_bytes


@pytest.fixture
def sample_plan_bytes() -> bytes:
    """A minimal valid MRDR workbook as bytes (3 tasks across 2 stages)."""
    wb, ws = _new_workbook()
    _populate_row(ws, 2, 1, "Pre-requisite", ("Y", "Y", "Y", "N"), "Provision VPC", "CA&T")
    _populate_row(ws, 3, 2, "Pre-requisite", ("N", "Y", "Y", "Y"), "Verify backups", "CA&T")
    _populate_row(ws, 4, 1, "MRDR", ("N", "Y", "Y", "Y"), "Stop EC2s", "DXC")
    return _workbook_to_bytes(wb)


@pytest.fixture
def s3() -> boto3.client:  # type: ignore[valid-type]
    """Start moto's S3 mock and yield a client bound to a seeded bucket."""
    with mock_aws():
        client = boto3.client("s3", region_name="eu-central-1")
        client.create_bucket(
            Bucket="agentic-dr-plans",
            CreateBucketConfiguration={"LocationConstraint": "eu-central-1"},
        )
        yield client


# -- AC 1: S3 URI happy path ------------------------------------------------------------


def test_s3_uri_happy_path(s3, sample_plan_bytes: bytes) -> None:
    s3.put_object(Bucket="agentic-dr-plans", Key="inputs/plan.xlsx", Body=sample_plan_bytes)

    plan = parse_mrdr_xlsx("s3://agentic-dr-plans/inputs/plan.xlsx", s3_client=s3)

    assert isinstance(plan, MrdrPlan)
    assert len(plan.tasks) == 3
    # Result equals the bytes-level parse (same input bytes).
    direct = parse_mrdr_xlsx_bytes(sample_plan_bytes)
    assert plan == direct


# -- AC 2: URI validation (no network call) ---------------------------------------------


@pytest.mark.parametrize(
    "bad_uri",
    [
        "https://example.com/file.xlsx",
        "file:///tmp/file.xlsx",
        "bucket/key",
        "s3://",
        "s3://bucket",  # no key
        "s3:///key",  # no bucket
    ],
)
def test_invalid_uris_rejected_before_network(bad_uri: str) -> None:
    with pytest.raises(ValueError):
        # Pass a client that would raise if accessed — proves no network call is made.
        class _ExplodingClient:
            def get_object(self, **kwargs):  # type: ignore[no-untyped-def]
                raise AssertionError("get_object should not be called for invalid URI")

        parse_mrdr_xlsx(bad_uri, s3_client=_ExplodingClient())


# -- AC 3: NoSuchKey mapping -------------------------------------------------------------


def test_no_such_key_mapped_to_file_not_found(s3) -> None:
    with pytest.raises(FileNotFoundError) as exc_info:
        parse_mrdr_xlsx("s3://agentic-dr-plans/inputs/missing.xlsx", s3_client=s3)
    # Error message includes the URI for easy debugging.
    assert "agentic-dr-plans/inputs/missing.xlsx" in str(exc_info.value)


def test_no_such_bucket_mapped_to_file_not_found(s3) -> None:
    with pytest.raises(FileNotFoundError):
        parse_mrdr_xlsx("s3://totally-nonexistent-bucket/key.xlsx", s3_client=s3)


# -- AC 4: Access denied mapping --------------------------------------------------------


def test_access_denied_mapped_to_permission_error() -> None:
    from botocore.exceptions import ClientError  # noqa: PLC0415

    class _DeniedClient:
        def get_object(self, **kwargs):  # type: ignore[no-untyped-def]
            raise ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "denied"}},
                "GetObject",
            )

    with pytest.raises(PermissionError) as exc_info:
        parse_mrdr_xlsx("s3://some-bucket/some-key.xlsx", s3_client=_DeniedClient())
    assert "access denied" in str(exc_info.value).lower()


# -- Body forwarding to parse_mrdr_xlsx_bytes -------------------------------------------


def test_parse_result_identical_to_bytes_api(s3, sample_plan_bytes: bytes) -> None:
    s3.put_object(Bucket="agentic-dr-plans", Key="p.xlsx", Body=sample_plan_bytes)
    from_s3 = parse_mrdr_xlsx("s3://agentic-dr-plans/p.xlsx", s3_client=s3)
    from_bytes = parse_mrdr_xlsx_bytes(sample_plan_bytes)
    # Structural equality (pydantic model equality is field-wise).
    assert from_s3 == from_bytes


# -- Arbitrary ClientError re-raises ----------------------------------------------------


def test_unexpected_client_error_propagates() -> None:
    from botocore.exceptions import ClientError  # noqa: PLC0415

    class _BadClient:
        def get_object(self, **kwargs):  # type: ignore[no-untyped-def]
            raise ClientError(
                {"Error": {"Code": "SomeOtherError", "Message": "boom"}},
                "GetObject",
            )

    # Should NOT be mapped to FileNotFoundError or PermissionError.
    with pytest.raises(ClientError):
        parse_mrdr_xlsx("s3://b/k.xlsx", s3_client=_BadClient())
