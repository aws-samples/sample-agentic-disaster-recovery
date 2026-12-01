# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Moto-backed unit tests for :mod:`app.coordination_agent.s3_io`."""

from __future__ import annotations

from typing import Iterator

import boto3
import pytest
from moto import mock_aws

from app.coordination_agent.s3_io import (
    build_output_key,
    download_plan,
    parse_s3_uri,
    presigned_download_url,
    upload_populated_log,
)


_REGION = "eu-central-1"
_BUCKET = "dr-plans-test"


@pytest.fixture
def s3() -> Iterator:
    with mock_aws():
        client = boto3.client("s3", region_name=_REGION)
        client.create_bucket(
            Bucket=_BUCKET,
            CreateBucketConfiguration={"LocationConstraint": _REGION},
        )
        yield client


# -- parse_s3_uri --------------------------------------------------------------


def test_parse_s3_uri_happy_path() -> None:
    assert parse_s3_uri("s3://my-bucket/path/file.xlsx") == (
        "my-bucket",
        "path/file.xlsx",
    )


def test_parse_s3_uri_preserves_nested_keys() -> None:
    bucket, key = parse_s3_uri("s3://b/outputs/exec-1/stage_MRDR.xlsx")
    assert bucket == "b"
    assert key == "outputs/exec-1/stage_MRDR.xlsx"


@pytest.mark.parametrize(
    "bad_uri",
    [
        "https://example.com/key",
        "file:///tmp/x",
        "s3://",
        "s3://bucket",  # no key
        "s3:///key",  # no bucket
        "",
    ],
)
def test_parse_s3_uri_rejects_invalid(bad_uri: str) -> None:
    with pytest.raises(ValueError):
        parse_s3_uri(bad_uri)


# -- download_plan -------------------------------------------------------------


def test_download_plan_round_trips(s3) -> None:
    s3.put_object(Bucket=_BUCKET, Key="inputs/plan.xlsx", Body=b"hello world")
    got = download_plan(f"s3://{_BUCKET}/inputs/plan.xlsx", s3_client=s3)
    assert got == b"hello world"


def test_download_plan_missing_key_mapped(s3) -> None:
    with pytest.raises(FileNotFoundError) as exc_info:
        download_plan(f"s3://{_BUCKET}/inputs/missing.xlsx", s3_client=s3)
    assert "missing.xlsx" in str(exc_info.value)


def test_download_plan_access_denied_mapped() -> None:
    from botocore.exceptions import ClientError  # noqa: PLC0415

    class _Denied:
        def get_object(self, **kwargs):  # type: ignore[no-untyped-def]
            raise ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "nope"}},
                "GetObject",
            )

    with pytest.raises(PermissionError):
        download_plan("s3://b/k", s3_client=_Denied())


# -- upload_populated_log ------------------------------------------------------


def test_build_output_key_format() -> None:
    assert build_output_key("exec-abc", "MRDR") == "outputs/exec-abc/stage_MRDR.xlsx"


def test_build_output_key_empty_execution_id_rejected() -> None:
    with pytest.raises(ValueError):
        build_output_key("", "MRDR")


def test_upload_populated_log_writes_and_returns_uri(s3) -> None:
    data = b"\x50\x4b\x03\x04"  # xlsx zip header bytes
    uri = upload_populated_log(
        bucket=_BUCKET,
        execution_id="exec-abc",
        stage="MRDR",
        data=data,
        s3_client=s3,
    )

    assert uri == f"s3://{_BUCKET}/outputs/exec-abc/stage_MRDR.xlsx"

    # Round-trip to confirm the bytes landed.
    got = s3.get_object(Bucket=_BUCKET, Key="outputs/exec-abc/stage_MRDR.xlsx")
    assert got["Body"].read() == data


def test_upload_populated_log_sets_xlsx_content_type(s3) -> None:
    upload_populated_log(
        bucket=_BUCKET, execution_id="e", stage="MRDR",
        data=b"x", s3_client=s3,
    )
    got = s3.get_object(Bucket=_BUCKET, Key="outputs/e/stage_MRDR.xlsx")
    assert got["ContentType"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml",
    )


def test_upload_populated_log_rejects_empty_bucket() -> None:
    with pytest.raises(ValueError):
        upload_populated_log(bucket="", execution_id="e", stage="MRDR", data=b"x")


def test_upload_populated_log_access_denied_mapped() -> None:
    from botocore.exceptions import ClientError  # noqa: PLC0415

    class _Denied:
        def put_object(self, **kwargs):  # type: ignore[no-untyped-def]
            raise ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "nope"}},
                "PutObject",
            )

    with pytest.raises(PermissionError):
        upload_populated_log(
            bucket="b", execution_id="e", stage="MRDR",
            data=b"x", s3_client=_Denied(),
        )


# -- presigned_download_url ----------------------------------------------------


def test_presigned_url_contains_bucket_key_and_expiry(s3) -> None:
    s3.put_object(Bucket=_BUCKET, Key="outputs/e/stage_MRDR.xlsx", Body=b"x")
    url = presigned_download_url(
        f"s3://{_BUCKET}/outputs/e/stage_MRDR.xlsx",
        expires_in=60,
        s3_client=s3,
    )

    assert url.startswith("https://")
    assert _BUCKET in url
    assert "outputs/e/stage_MRDR.xlsx" in url
    assert "X-Amz-Expires=60" in url


def test_presigned_url_rejects_non_positive_expiry() -> None:
    with pytest.raises(ValueError):
        presigned_download_url("s3://b/k", expires_in=0)
    with pytest.raises(ValueError):
        presigned_download_url("s3://b/k", expires_in=-1)


def test_presigned_url_rejects_invalid_uri() -> None:
    with pytest.raises(ValueError):
        presigned_download_url("not-s3://b/k")
