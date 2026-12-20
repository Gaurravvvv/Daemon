import logging
import os
import time
from typing import Any, Dict, Optional

import boto3
from botocore.client import Config
import requests

logger = logging.getLogger(__name__)

_RETRYABLE_HTTP_STATUS = frozenset({429, 500, 502, 503, 504})
_RETRYABLE_REQUEST_EXC = (
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
    requests.exceptions.SSLError,
)


def _is_retryable_http_error(exc: requests.exceptions.HTTPError) -> bool:
    resp = getattr(exc, "response", None)
    status = getattr(resp, "status_code", None)
    return isinstance(status, int) and status in _RETRYABLE_HTTP_STATUS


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
        region_name = (os.environ.get("MINIO_REGION") or "us-east-1").strip() or "us-east-1"
        addressing_style = (os.environ.get("S3_ADDRESSING_STYLE") or "auto").strip().lower()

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

        s3_config_kwargs: Dict[str, Any] = {
            "signature_version": "s3v4",
            "connect_timeout": 5,
            "retries": {"max_attempts": 2},
            "request_checksum_calculation": "when_required",
            "response_checksum_validation": "when_required",
        }
        if addressing_style in ("path", "virtual"):
            s3_config_kwargs["s3"] = {"addressing_style": addressing_style}

        self._s3 = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region_name,
            config=Config(**s3_config_kwargs),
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
        """Stream an object from a presigned GET URL to disk with retries and Content-Length check."""
        parent = os.path.dirname(os.path.abspath(file_path))
        if parent:
            os.makedirs(parent, exist_ok=True)

        max_attempts = 3
        for attempt in range(max_attempts):
            try:
                with requests.get(url, stream=True, timeout=timeout) as resp:
                    status_code = getattr(resp, "status_code", None)
                    if isinstance(status_code, int) and status_code in _RETRYABLE_HTTP_STATUS:
                        raise requests.exceptions.HTTPError(
                            f"HTTP {status_code} downloading presigned URL",
                            response=resp,
                        )
                    resp.raise_for_status()

                    bytes_written = 0
                    with open(file_path, "wb") as fh:
                        for chunk in resp.iter_content(chunk_size=1024 * 1024):
                            if chunk:
                                fh.write(chunk)
                                bytes_written += len(chunk)

                    headers = getattr(resp, "headers", None)
                    raw_cl = headers.get("Content-Length") if headers is not None and hasattr(headers, "get") else None
                    if isinstance(raw_cl, int) or (isinstance(raw_cl, str) and raw_cl.strip().isdigit()):
                        expected_len = int(raw_cl)
                        if bytes_written != expected_len:
                            raise IOError(
                                f"Truncated presigned download: expected {expected_len} bytes, got {bytes_written}"
                            )

                logger.info(f"Downloaded presigned URL to {file_path}")
                return file_path
            except (*_RETRYABLE_REQUEST_EXC, IOError) as exc:
                if os.path.exists(file_path):
                    try:
                        os.remove(file_path)
                    except OSError:
                        pass
                if attempt + 1 >= max_attempts:
                    raise
                delay = 1.0 * (2 ** attempt)
                logger.warning(f"Presigned GET attempt {attempt + 1} failed ({exc}); retrying in {delay}s...")
                time.sleep(delay)
            except requests.exceptions.HTTPError as exc:
                if os.path.exists(file_path):
                    try:
                        os.remove(file_path)
                    except OSError:
                        pass
                if not _is_retryable_http_error(exc) or attempt + 1 >= max_attempts:
                    raise
                delay = 1.0 * (2 ** attempt)
                logger.warning(f"Presigned GET attempt {attempt + 1} failed ({exc}); retrying in {delay}s...")
                time.sleep(delay)

        raise IOError(f"Failed to download presigned URL after {max_attempts} attempts")

    def upload_to_url(self, url: str, file_path: str, timeout: int = 120) -> bool:
        """Stream a local file to a presigned PUT URL via HTTP with retries and explicit Content-Length."""
        file_size = os.path.getsize(file_path)
        max_attempts = 3
        for attempt in range(max_attempts):
            try:
                with open(file_path, "rb") as fh:
                    resp = requests.put(
                        url,
                        data=fh,
                        headers={"Content-Length": str(file_size)},
                        allow_redirects=False,
                        timeout=timeout,
                    )
                status_code = getattr(resp, "status_code", None)
                if isinstance(status_code, int) and status_code in _RETRYABLE_HTTP_STATUS:
                    raise requests.exceptions.HTTPError(
                        f"HTTP {status_code} uploading to presigned URL",
                        response=resp,
                    )
                resp.raise_for_status()
                logger.info(f"Uploaded {file_path} via presigned PUT URL")
                return True
            except _RETRYABLE_REQUEST_EXC as exc:
                if attempt + 1 >= max_attempts:
                    raise
                delay = 1.0 * (2 ** attempt)
                logger.warning(f"Presigned PUT attempt {attempt + 1} failed ({exc}); retrying in {delay}s...")
                time.sleep(delay)
            except requests.exceptions.HTTPError as exc:
                if not _is_retryable_http_error(exc) or attempt + 1 >= max_attempts:
                    raise
                delay = 1.0 * (2 ** attempt)
                logger.warning(f"Presigned PUT attempt {attempt + 1} failed ({exc}); retrying in {delay}s...")
                time.sleep(delay)

        raise IOError(f"Failed to upload {file_path} to presigned URL after {max_attempts} attempts")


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
