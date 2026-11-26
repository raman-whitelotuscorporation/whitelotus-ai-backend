"""
rest_api/s3.py — Thin boto3 wrapper for S3 file operations.
S3 upload happens in rest_api before the RabbitMQ call to rag service.
If S3_BUCKET_NAME is empty, S3 upload is skipped (local/dev mode).
"""
from __future__ import annotations
import logging
import boto3
from botocore.exceptions import BotoCoreError, ClientError
from package.app.settings import settings

logger = logging.getLogger(__name__)


def _client():
    kwargs: dict = dict(
        region_name=settings.AWS_REGION,
        aws_access_key_id=settings.AWS_ACCESS_KEY_ID or None,
        aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY or None,
    )
    if settings.AWS_ENDPOINT_URL:
        kwargs["endpoint_url"] = settings.AWS_ENDPOINT_URL
    return boto3.client("s3", **kwargs)


def upload_file(raw: bytes, s3_key: str, content_type: str = "application/octet-stream") -> str | None:
    """Upload bytes to S3. Returns s3_key on success, None if S3 not configured."""
    if not settings.S3_BUCKET_NAME:
        return None
    try:
        _client().put_object(
            Bucket=settings.S3_BUCKET_NAME,
            Key=s3_key,
            Body=raw,
            ContentType=content_type,
        )
        logger.info("S3 upload OK: s3://%s/%s", settings.S3_BUCKET_NAME, s3_key)
        return s3_key
    except (BotoCoreError, ClientError) as e:
        logger.error("S3 upload failed key=%s: %s", s3_key, e)
        raise


def delete_file(s3_key: str) -> None:
    """Delete an object from S3. No-op if S3 not configured or key is empty."""
    if not settings.S3_BUCKET_NAME or not s3_key:
        return
    try:
        _client().delete_object(Bucket=settings.S3_BUCKET_NAME, Key=s3_key)
        logger.info("S3 delete OK: s3://%s/%s", settings.S3_BUCKET_NAME, s3_key)
    except (BotoCoreError, ClientError) as e:
        logger.warning("S3 delete failed key=%s: %s", s3_key, e)
