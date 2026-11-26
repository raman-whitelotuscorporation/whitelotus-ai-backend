"""
rag/s3.py — Thin boto3 wrapper for S3 delete used during document deletion.
If S3_BUCKET_NAME is empty, all operations are no-ops (local/dev mode).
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


def delete_file(s3_key: str) -> None:
    """Delete an object from S3. No-op if S3 not configured or key is empty."""
    if not settings.S3_BUCKET_NAME or not s3_key:
        return
    try:
        _client().delete_object(Bucket=settings.S3_BUCKET_NAME, Key=s3_key)
        logger.info("S3 delete OK: s3://%s/%s", settings.S3_BUCKET_NAME, s3_key)
    except (BotoCoreError, ClientError) as e:
        logger.warning("S3 delete failed key=%s: %s", s3_key, e)
