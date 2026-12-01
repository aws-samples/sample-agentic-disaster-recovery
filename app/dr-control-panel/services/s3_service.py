"""S3 service layer for the DR Control Panel.

Provides async operations for uploading, verifying, and deleting MRDR plan
workbooks in the configured PLANS_BUCKET using aioboto3.
"""

import logging

import aioboto3
from botocore.exceptions import ClientError

from config import get_settings

logger = logging.getLogger(__name__)

# Maximum allowed file size: 10 MB
MAX_FILE_SIZE_BYTES = 10 * 1024 * 1024


class S3Service:
    """Async S3 operations for MRDR plan uploads.

    Objects are stored at: s3://{PLANS_BUCKET}/{app_id}/mrdr-plan.xlsx
    """

    def __init__(self) -> None:
        settings = get_settings()
        self._bucket = settings.PLANS_BUCKET
        self._region = settings.REGION
        self._session = aioboto3.Session()

    def _build_key(self, app_id: str) -> str:
        """Build the S3 object key for a given application."""
        return f"{app_id}/mrdr-plan.xlsx"

    async def upload_mrdr_plan(
        self, app_id: str, file_content: bytes, content_type: str
    ) -> str:
        """Upload an MRDR plan to S3 at {app_id}/mrdr-plan.xlsx.

        Args:
            app_id: The application identifier.
            file_content: Raw bytes of the MRDR plan file.
            content_type: MIME type of the uploaded file.

        Returns:
            The S3 URI of the uploaded object (s3://{bucket}/{key}).

        Raises:
            ValueError: If file_content exceeds 10 MB.
        """
        if len(file_content) > MAX_FILE_SIZE_BYTES:
            raise ValueError(
                f"File size ({len(file_content)} bytes) exceeds the "
                f"maximum allowed size of {MAX_FILE_SIZE_BYTES} bytes (10 MB)"
            )

        key = self._build_key(app_id)

        try:
            async with self._session.client(
                "s3", region_name=self._region
            ) as s3_client:
                await s3_client.put_object(
                    Bucket=self._bucket,
                    Key=key,
                    Body=file_content,
                    ContentType=content_type,
                )
        except Exception as exc:
            logger.error(
                "Failed to upload MRDR plan to S3",
                extra={
                    "action": "upload_mrdr_plan",
                    "app_id": app_id,
                    "bucket": self._bucket,
                    "key": key,
                    "error": str(exc),
                },
                exc_info=True,
            )
            raise

        s3_uri = f"s3://{self._bucket}/{key}"
        logger.info(
            "MRDR plan uploaded successfully",
            extra={"app_id": app_id, "s3_uri": s3_uri},
        )
        return s3_uri

    async def verify_upload(self, app_id: str) -> bool:
        """Verify that the MRDR plan exists at the expected S3 key via HEAD request.

        Args:
            app_id: The application identifier.

        Returns:
            True if the object exists, False otherwise.
        """
        key = self._build_key(app_id)

        try:
            async with self._session.client(
                "s3", region_name=self._region
            ) as s3_client:
                await s3_client.head_object(Bucket=self._bucket, Key=key)
                return True
        except ClientError as exc:
            error_code = exc.response["Error"]["Code"]
            if error_code == "404":
                logger.warning(
                    "MRDR plan not found at expected key",
                    extra={
                        "action": "verify_upload",
                        "app_id": app_id,
                        "bucket": self._bucket,
                        "key": key,
                    },
                )
                return False
            logger.error(
                "Failed to verify MRDR plan upload",
                extra={
                    "action": "verify_upload",
                    "app_id": app_id,
                    "bucket": self._bucket,
                    "key": key,
                    "error": str(exc),
                },
                exc_info=True,
            )
            raise
        except Exception as exc:
            logger.error(
                "Failed to verify MRDR plan upload",
                extra={
                    "action": "verify_upload",
                    "app_id": app_id,
                    "bucket": self._bucket,
                    "key": key,
                    "error": str(exc),
                },
                exc_info=True,
            )
            raise

    async def delete_mrdr_plan(self, app_id: str) -> None:
        """Delete the MRDR plan from S3 (compensating action).

        Used when the DynamoDB write fails after a successful S3 upload,
        to maintain consistency between the registry and plan storage.

        Args:
            app_id: The application identifier.
        """
        key = self._build_key(app_id)

        try:
            async with self._session.client(
                "s3", region_name=self._region
            ) as s3_client:
                await s3_client.delete_object(Bucket=self._bucket, Key=key)
        except Exception as exc:
            logger.error(
                "Failed to delete MRDR plan from S3 (compensating action)",
                extra={
                    "action": "delete_mrdr_plan",
                    "app_id": app_id,
                    "bucket": self._bucket,
                    "key": key,
                    "error": str(exc),
                },
                exc_info=True,
            )
            raise

        logger.info(
            "MRDR plan deleted (compensating action)",
            extra={"app_id": app_id, "bucket": self._bucket, "key": key},
        )
