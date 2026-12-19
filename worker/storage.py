import logging
import os
from typing import Any, Optional

import boto3
from botocore.client import Config
import requests

logger = logging.getLogger(__name__)


class MinioStorage:
    """Worker storage client supporting presigned HTTP transfers and lazy dev-only S3 fallback."""

    def __init__(self) -> None:
        self._s3 = None

    def _get_s3(self):
        """Lazily initialize boto3 S3 client without shipping hardcoded production credentials."""
        if self._s3 is not None:
            return self._s3

        endpoint = (os.environ.get("MINIO_URL") or "").strip()
        access_key = (os.environ.get("MINIO_ACCESS_KEY") or "").strip()
        secret_key = (os.environ.get("MINIO_SECRET_KEY") or "").strip()

        daemon_env = os.environ.get("DAEMON_ENV", "development").strip().lower()
        allow_dev_fallback = os.environ.get("ALLOW_MINIO_DEV_FALLBACK", "true").strip().lower() in (
            "1",
            "true",
            "yes",
        )

        if not access_key or not secret_key:
            if daemon_env == "development" and allow_dev_fallback:
                endpoint = endpoint or "http://localhost:9090"
                access_key = access_key or "Gaurav"
                secret_key = secret_key or "password123"
            else:
                raise RuntimeError(
                    "MinIO credentials not configured for direct S3 access; presigned URLs are required"
                )
        else:
            endpoint = endpoint or "http://localhost:9090"

        self._s3 = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            config=Config(
                signature_version="s3v4",
                connect_timeout=5,
                retries={"max_attempts": 2},
            ),
        )
        logger.info(f"Initialized MinIO S3 client at {endpoint}")
        return self._s3

    @property
    def s3(self):
        return self._get_s3()

    def download_data(self, bucket: str, object_name: str, file_path: str):
        try:
            parent = os.path.dirname(os.path.abspath(file_path))
            if parent:
                os.makedirs(parent, exist_ok=True)
            self._get_s3().download_file(bucket, object_name, file_path)
            logger.info(f"Downloaded {object_name} to {file_path}")
            return file_path
        except Exception as e:
            logger.error(f"Failed to download {object_name}: {e}")
            return None

    def upload_result(self, bucket: str, file_path: str, object_name: str):
        try:
            self._get_s3().upload_file(file_path, bucket, object_name)
            logger.info(f"Uploaded {file_path} to {bucket}/{object_name}")
            return f"minio://{bucket}/{object_name}"
        except Exception as e:
            logger.error(f"Failed to upload {file_path}: {e}")
            return None

    def download_from_url(self, url: str, file_path: str, timeout: int = 120) -> str:
        """Stream an object from a presigned GET URL directly to disk."""
        parent = os.path.dirname(os.path.abspath(file_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with requests.get(url, stream=True, timeout=timeout) as resp:
            resp.raise_for_status()
            with open(file_path, "wb") as fh:
                for chunk in resp.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        fh.write(chunk)
        logger.info(f"Downloaded presigned URL to {file_path}")
        return file_path

    def upload_to_url(self, url: str, file_path: str, timeout: int = 120) -> bool:
        """Stream a local file to a presigned PUT URL via HTTP."""
        with open(file_path, "rb") as fh:
            resp = requests.put(url, data=fh, timeout=timeout)
            resp.raise_for_status()
        logger.info(f"Uploaded {file_path} via presigned PUT URL")
        return True


def should_use_presigned_download(storage_obj: Any, presigned_url: Optional[str]) -> bool:
    """Return True if presigned download should be used instead of monkeypatched download_data."""
    if not presigned_url:
        return False
    if not callable(getattr(storage_obj, "download_from_url", None)):
        return False
    inst_dict = getattr(storage_obj, "__dict__", {})
    if "download_data" in inst_dict and "download_from_url" not in inst_dict:
        return False
    return True


def should_use_presigned_upload(storage_obj: Any, presigned_url: Optional[str]) -> bool:
    """Return True if presigned upload should be used instead of monkeypatched upload_result."""
    if not presigned_url:
        return False
    if not callable(getattr(storage_obj, "upload_to_url", None)):
        return False
    inst_dict = getattr(storage_obj, "__dict__", {})
    if "upload_result" in inst_dict and "upload_to_url" not in inst_dict:
        return False
    return True


storage = MinioStorage()
