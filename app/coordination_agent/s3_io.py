# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""S3 input/output helpers for the coordinator.

The only S3 touchpoints the coordinator has:

- :func:`parse_s3_uri` — canonical ``s3://bucket/key`` parser (shared with
  :mod:`.mrdr_parser`).
- :func:`download_plan` — download the bytes of an MRDR plan xlsx.
- :func:`upload_populated_log` — write a per-stage populated log xlsx under
  the ``outputs/{execution_id}/stage_{stage}.xlsx`` convention.
- :func:`presigned_download_url` — generate a short-lived presigned URL for
  the UI / CLI to download a log.
"""

from __future__ import annotations

from typing import Any


def parse_s3_uri(uri: str) -> tuple[str, str]:
    """Parse an ``s3://bucket/key`` URI.

    Args:
        uri: Must start with ``s3://``. Both the bucket and the key are
            required; an empty bucket or empty key raises ``ValueError``.

    Returns:
        ``(bucket, key)`` tuple.

    Raises:
        ValueError: The URI is not of the form ``s3://<bucket>/<key>``.
    """
    if not isinstance(uri, str) or not uri.startswith("s3://"):
        raise ValueError(f"invalid S3 URI {uri!r}: must start with 's3://'")

    without_scheme = uri[len("s3://") :]
    if "/" not in without_scheme:
        raise ValueError(f"invalid S3 URI {uri!r}: missing key (expected s3://bucket/key)")

    bucket, _, key = without_scheme.partition("/")
    if not bucket or not key:
        raise ValueError(f"invalid S3 URI {uri!r}: empty bucket or key")
    return bucket, key


def _default_client() -> Any:
    """Construct a default boto3 S3 client. Kept in a helper so tests can stub it."""
    import boto3  # noqa: PLC0415

    return boto3.client("s3")


def download_plan(s3_uri: str, s3_client: Any = None) -> bytes:
    """Download the bytes at ``s3_uri``.

    Args:
        s3_uri: ``s3://bucket/key``.
        s3_client: Optional injected client (tests pass a moto-backed client).

    Returns:
        The object body as bytes.

    Raises:
        ValueError: Non-``s3://`` URI.
        FileNotFoundError: The key (or its bucket) does not exist.
        PermissionError: The caller is not authorised to read the object.
    """
    from botocore.exceptions import ClientError  # noqa: PLC0415

    bucket, key = parse_s3_uri(s3_uri)
    client = s3_client if s3_client is not None else _default_client()
    try:
        response = client.get_object(Bucket=bucket, Key=key)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in ("NoSuchKey", "404", "NoSuchBucket"):
            raise FileNotFoundError(f"{s3_uri}: key not found") from exc
        if code in ("AccessDenied", "403"):
            raise PermissionError(f"{s3_uri}: access denied") from exc
        raise

    return response["Body"].read()


def build_output_key(execution_id: str, stage: str) -> str:
    """Return ``outputs/{execution_id}/stage_{stage}.xlsx`` — the canonical key."""
    if not execution_id:
        raise ValueError("execution_id must not be empty")
    if not stage:
        raise ValueError("stage must not be empty")
    return f"outputs/{execution_id}/stage_{stage}.xlsx"


def upload_populated_log(
    bucket: str,
    execution_id: str,
    stage: str,
    data: bytes,
    s3_client: Any = None,
) -> str:
    """Upload a populated log xlsx and return the resulting ``s3://`` URI.

    Args:
        bucket: Destination bucket name.
        execution_id: Run id (forms part of the key).
        stage: Stage name (``Pre-requisite``, ``MRDR``, ``MRDR-Failback``).
        data: Raw xlsx bytes.
        s3_client: Optional injected client.

    Returns:
        ``s3://{bucket}/outputs/{execution_id}/stage_{stage}.xlsx``.

    Raises:
        PermissionError: The caller is not authorised to write.
    """
    from botocore.exceptions import ClientError  # noqa: PLC0415

    if not bucket:
        raise ValueError("bucket must not be empty")

    key = build_output_key(execution_id, stage)
    client = s3_client if s3_client is not None else _default_client()
    try:
        client.put_object(
            Bucket=bucket,
            Key=key,
            Body=data,
            ContentType=(
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            ),
        )
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in ("AccessDenied", "403"):
            raise PermissionError(f"s3://{bucket}/{key}: access denied") from exc
        raise

    return f"s3://{bucket}/{key}"


def presigned_download_url(
    s3_uri: str,
    expires_in: int = 3600,
    s3_client: Any = None,
) -> str:
    """Generate a short-lived presigned URL for downloading ``s3_uri``.

    Args:
        s3_uri: ``s3://bucket/key``.
        expires_in: TTL in seconds (default: 1 hour).
        s3_client: Optional injected client.

    Returns:
        An HTTPS URL that embeds the presigned credentials.

    Raises:
        ValueError: Non-``s3://`` URI or non-positive ``expires_in``.
    """
    if not isinstance(expires_in, int) or expires_in <= 0:
        raise ValueError(f"expires_in must be a positive integer, got {expires_in!r}")

    bucket, key = parse_s3_uri(s3_uri)
    client = s3_client if s3_client is not None else _default_client()
    return client.generate_presigned_url(
        ClientMethod="get_object",
        Params={"Bucket": bucket, "Key": key},
        ExpiresIn=expires_in,
    )


__all__ = [
    "build_output_key",
    "download_plan",
    "parse_s3_uri",
    "presigned_download_url",
    "upload_populated_log",
]
