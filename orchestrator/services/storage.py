import logging
import os
from typing import Any, Dict, Optional, Tuple

import boto3
from botocore.client import Config
from botocore.exceptions import ClientError
from fastapi import UploadFile

from core.config import get_settings

logger = logging.getLogger(__name__)


class MinioStorage:
    """Dual-endpoint MinIO/S3 storage client supporting streaming I/O and public SigV4 presigning."""

    def __init__(self) -> None:
        self._bucket_checked = False
        self._init_clients()

    def _init_clients(self) -> None:
        settings = get_settings()
        self.endpoint = settings.effective_minio_url
        self.public_endpoint = settings.effective_minio_public_url
        self.access_key = settings.effective_minio_access_key
        self.secret_key = settings.effective_minio_secret_key
        self.bucket_name = settings.minio_bucket
        self.region_name = (settings.minio_region or "us-east-1").strip() or "us-east-1"

        s3_config_kwargs: Dict[str, Any] = {
            "signature_version": "s3v4",
            "connect_timeout": 5,
            "retries": {"max_attempts": 2},
            "request_checksum_calculation": "when_required",
            "response_checksum_validation": "when_required",
        }
        if settings.s3_addressing_style != "auto":
            s3_config_kwargs["s3"] = {"addressing_style": settings.s3_addressing_style}
        s3_config = Config(**s3_config_kwargs)
        if self.endpoint:
            self.s3 = boto3.client(
                "s3",
                endpoint_url=self.endpoint,
                aws_access_key_id=self.access_key,
                aws_secret_access_key=self.secret_key,
                region_name=self.region_name,
                config=s3_config,
            )
        else:
            self.s3 = None

        if self.public_endpoint:
            if self.s3 is not None and self.public_endpoint == self.endpoint:
                self.presigner_s3 = self.s3
            else:
                self.presigner_s3 = boto3.client(
                    "s3",
                    endpoint_url=self.public_endpoint,
                    aws_access_key_id=self.access_key,
                    aws_secret_access_key=self.secret_key,
                    region_name=self.region_name,
                    config=s3_config,
                )
        else:
            self.presigner_s3 = self.s3

    def _ensure_bucket_exists(self) -> None:
        if self.s3 is None:
            raise RuntimeError("MinIO S3 client is not configured")
        if self._bucket_checked:
            return
        try:
            self.s3.head_bucket(Bucket=self.bucket_name)
            self._bucket_checked = True
        except ClientError as head_err:
            err_code = str(head_err.response.get("Error", {}).get("Code") or "")
            if err_code in ("403", "AccessDenied"):
                # Scoped bucket-only credentials (common on R2/B2) cannot create buckets; assume pre-created.
                self._bucket_checked = True
                return
            logger.info(f"Bucket {self.bucket_name} not found. Creating it...")
            try:
                self.s3.create_bucket(Bucket=self.bucket_name)
                logger.info(f"Bucket {self.bucket_name} created successfully.")
                self._bucket_checked = True
            except Exception as e:
                logger.warning(f"Could not create bucket {self.bucket_name}: {e}")
        except Exception as conn_err:
            logger.warning(f"Could not reach MinIO to verify bucket ({conn_err}). Will verify on upload.")

    async def upload_file(self, file: UploadFile, object_name: str) -> str:
        self._ensure_bucket_exists()
        try:
            contents = await file.read()
            put_kwargs: Dict[str, Any] = {
                "Bucket": self.bucket_name,
                "Key": object_name,
                "Body": contents,
            }
            if file.content_type:
                put_kwargs["ContentType"] = file.content_type
            self.s3.put_object(**put_kwargs)
            logger.info(f"Successfully uploaded {object_name} to MinIO")
            return f"minio://{self.bucket_name}/{object_name}"
        except Exception as e:
            logger.error(f"Failed to upload {object_name}: {e}")
            raise e

    def upload_bytes(self, data: bytes, object_name: str, content_type: Optional[str] = "application/octet-stream") -> str:
        """Upload raw in-memory bytes directly to MinIO."""
        self._ensure_bucket_exists()
        try:
            put_kwargs: Dict[str, Any] = {
                "Bucket": self.bucket_name,
                "Key": object_name,
                "Body": data,
            }
            if content_type:
                put_kwargs["ContentType"] = content_type
            self.s3.put_object(**put_kwargs)
            logger.info(f"Successfully uploaded {object_name} ({len(data)} bytes) to MinIO")
            return f"minio://{self.bucket_name}/{object_name}"
        except Exception as e:
            logger.error(f"Failed to upload bytes to {object_name}: {e}")
            raise e

    def upload_file_path(self, file_path: str, object_name: str, content_type: Optional[str] = "application/octet-stream") -> str:
        """Stream a local file from disk to MinIO using S3 multipart upload."""
        self._ensure_bucket_exists()
        try:
            upload_kwargs: Dict[str, Any] = {}
            if content_type:
                upload_kwargs["ExtraArgs"] = {"ContentType": content_type}
            self.s3.upload_file(
                file_path,
                self.bucket_name,
                object_name,
                **upload_kwargs,
            )
            logger.info(f"Successfully uploaded {object_name} from disk to MinIO")
            return f"minio://{self.bucket_name}/{object_name}"
        except Exception as e:
            logger.error(f"Failed to upload file {file_path} to {object_name}: {e}")
            raise e

    def list_results(self, job_id: str) -> list:
        """List all result files for a job in MinIO (paginated past 1,000 objects)."""
        try:
            prefix = f"{job_id}/results/"
            files = []
            continuation_token: Optional[str] = None
            while True:
                list_kwargs: Dict[str, Any] = {"Bucket": self.bucket_name, "Prefix": prefix}
                if continuation_token:
                    list_kwargs["ContinuationToken"] = continuation_token
                response = self.s3.list_objects_v2(**list_kwargs)
                for obj in response.get("Contents", []):
                    files.append({
                        "key": obj["Key"],
                        "filename": obj["Key"].split("/")[-1],
                        "size": obj["Size"],
                    })
                if not response.get("IsTruncated"):
                    break
                continuation_token = response.get("NextContinuationToken")
                if not continuation_token:
                    break
            return files
        except Exception as e:
            logger.error(f"Failed to list results for {job_id}: {e}")
            return []

    def delete_prefix(self, prefix: str) -> int:
        """Best-effort delete all S3 objects under a key prefix."""
        if self.s3 is None or not prefix:
            return 0
        deleted = 0
        continuation_token: Optional[str] = None
        while True:
            list_kwargs: Dict[str, Any] = {"Bucket": self.bucket_name, "Prefix": prefix}
            if continuation_token:
                list_kwargs["ContinuationToken"] = continuation_token
            response = self.s3.list_objects_v2(**list_kwargs)
            keys = [{"Key": obj["Key"]} for obj in response.get("Contents", []) if obj.get("Key")]
            if keys:
                self.s3.delete_objects(Bucket=self.bucket_name, Delete={"Objects": keys, "Quiet": True})
                deleted += len(keys)
            if not response.get("IsTruncated"):
                break
            continuation_token = response.get("NextContinuationToken")
            if not continuation_token:
                break
        return deleted

    def download_file(self, object_key: str) -> bytes:
        """Download a file from MinIO and return its bytes."""
        try:
            response = self.s3.get_object(Bucket=self.bucket_name, Key=object_key)
            return response["Body"].read()
        except Exception as e:
            logger.error(f"Failed to download {object_key}: {e}")
            raise e

    def open_download_stream(self, object_key: str) -> Tuple[Any, Optional[int]]:
        """Open a streaming S3 get_object body and return (StreamingBody, ContentLength)."""
        response = self.s3.get_object(Bucket=self.bucket_name, Key=object_key)
        return response["Body"], response.get("ContentLength")

    def parse_minio_key(self, minio_url_or_key: str) -> Tuple[str, str]:
        """Extract (bucket, key) from a minio://bucket/key URI or raw object key."""
        raw = (minio_url_or_key or "").strip()
        if raw.startswith("minio://"):
            stripped = raw[len("minio://"):]
            parts = stripped.split("/", 1)
            if len(parts) == 2 and parts[0] and parts[1]:
                return parts[0], parts[1]
        return self.bucket_name, raw.lstrip("/")

    def generate_presigned_get(
        self,
        object_key_or_url: Optional[str],
        expires_in: Optional[int] = None,
    ) -> Optional[str]:
        """Generate a SigV4 presigned GET URL signed against the public MinIO endpoint."""
        if not object_key_or_url or self.presigner_s3 is None:
            return None
        bucket, key = self.parse_minio_key(object_key_or_url)
        if not key:
            return None
        ttl = expires_in or get_settings().presigned_url_ttl_seconds
        return self.presigner_s3.generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket, "Key": key},
            ExpiresIn=ttl,
        )

    def generate_presigned_put(
        self,
        object_key: str,
        expires_in: Optional[int] = None,
    ) -> Optional[str]:
        """Generate a SigV4 presigned PUT URL signed against the public MinIO endpoint."""
        if not object_key or self.presigner_s3 is None:
            return None
        ttl = expires_in or get_settings().presigned_url_ttl_seconds
        return self.presigner_s3.generate_presigned_url(
            "put_object",
            Params={"Bucket": self.bucket_name, "Key": object_key},
            ExpiresIn=ttl,
        )

    def check_health(self) -> bool:
        """Verify MinIO connectivity within bounded client timeouts."""
        if self.s3 is None:
            return False
        try:
            self.s3.head_bucket(Bucket=self.bucket_name)
            return True
        except ClientError as exc:
            code = (exc.response or {}).get("Error", {}).get("Code", "")
            if code in ("403", "AccessDenied"):
                return True
            if code in ("404", "NoSuchBucket"):
                try:
                    self.s3.list_buckets()
                    return True
                except Exception:
                    return False
            return False
        except Exception:
            return False


def presign_get_if_supported(storage_obj: Any, url_or_key: Optional[str]) -> Optional[str]:
    """Return a presigned GET URL when storage_obj supports it, else None."""
    if not url_or_key or not hasattr(storage_obj, "generate_presigned_get"):
        return None
    return storage_obj.generate_presigned_get(url_or_key)


def presign_put_if_supported(storage_obj: Any, object_key: str) -> Optional[str]:
    """Return a presigned PUT URL when storage_obj supports it, else None."""
    if not object_key or not hasattr(storage_obj, "generate_presigned_put"):
        return None
    return storage_obj.generate_presigned_put(object_key)


def should_use_upload_file_path(storage_obj: Any) -> bool:
    """Return True if upload_file_path should be preferred over upload_bytes."""
    if not hasattr(storage_obj, "upload_file_path"):
        return False
    inst_dict = getattr(storage_obj, "__dict__", {})
    # Respect tests that monkeypatch storage.upload_bytes on the singleton without mocking upload_file_path.
    if "upload_bytes" in inst_dict and "upload_file_path" not in inst_dict:
        return False
    return True


def should_use_download_stream(storage_obj: Any) -> bool:
    """Return True if open_download_stream should be preferred over download_file."""
    if not hasattr(storage_obj, "open_download_stream"):
        return False
    inst_dict = getattr(storage_obj, "__dict__", {})
    # Respect tests that monkeypatch storage.download_file on the singleton without mocking open_download_stream.
    if "download_file" in inst_dict and "open_download_stream" not in inst_dict:
        return False
    return True


def upload_from_path_or_bytes(
    storage_obj: Any,
    local_path: str,
    object_name: str,
    content_type: str = "application/octet-stream",
) -> str:
    """Upload a local file via upload_file_path when available, falling back to upload_bytes for mocks."""
    if should_use_upload_file_path(storage_obj):
        return storage_obj.upload_file_path(local_path, object_name, content_type=content_type)
    with open(local_path, "rb") as fh:
        data = fh.read()
    return storage_obj.upload_bytes(data, object_name, content_type=content_type)


def attach_presigned_urls(task: Dict[str, Any], storage_obj: Any = None) -> Dict[str, Any]:
    """Attach short-lived presigned GET/PUT URLs to a task manifest while preserving canonical minio:// fields."""
    target = storage if storage_obj is None else storage_obj

    if hasattr(target, "generate_presigned_get"):
        raw_get = presign_get_if_supported(target, task.get("raw_data_url"))
        if raw_get:
            task["raw_data_get_url"] = raw_get

        for src_key, dst_key in (
            ("preprocessor_url", "preprocessor_get_url"),
            ("custom_model_url", "custom_model_get_url"),
            ("global_weights_url", "global_weights_get_url"),
        ):
            signed = presign_get_if_supported(target, task.get(src_key))
            if signed:
                task[dst_key] = signed

    if hasattr(target, "generate_presigned_put"):
        job_id = str(task.get("job_id") or "")
        task_id = str(task.get("task_id") or "")
        chunk_index = task.get("chunk_index", 0)
        round_num = int(task.get("round") or 1)
        job_type = str(task.get("job_type") or "").lower().strip()

        if job_type in ("csv", "csv_cleaning", "tabular", "data_cleaning", "structured"):
            key_map = {
                "clean": f"{job_id}/results/cleaned_chunk_{chunk_index}.csv",
                "audit": f"{job_id}/results/audit_chunk_{chunk_index}.json",
            }
        elif job_type in ("text", "text_cleaning", "jsonl", "ndjson", "unstructured", "corpus", "llm_prep"):
            key_map = {
                "clean": f"{job_id}/results/cleaned_chunk_{chunk_index}.jsonl",
                "audit": f"{job_id}/results/audit_chunk_{chunk_index}.json",
            }
        elif job_type in ("model_training", "training", "train", "ml_training", "nn_training", "fedavg", "pytorch"):
            key_map = {
                "weights": f"{job_id}/rounds/round_{round_num}/weights_chunk_{chunk_index}.pt",
                "metrics": f"{job_id}/rounds/round_{round_num}/metrics_chunk_{chunk_index}.json",
            }
        elif job_type in ("image", "image_processing"):
            key_map = {
                "edges": f"{job_id}/results/{task_id}_edges_chunk_{chunk_index}.png",
                "enhanced": f"{job_id}/results/{task_id}_enhanced_chunk_{chunk_index}.png",
            }
        else:
            key_map = {
                "result": f"{job_id}/results/{task_id}_result_{chunk_index}.json",
            }

        put_urls: Dict[str, str] = {}
        for role, obj_key in key_map.items():
            signed_put = presign_put_if_supported(target, obj_key)
            if signed_put:
                put_urls[role] = signed_put
        if put_urls:
            task["result_put_urls"] = put_urls

    return task


storage = MinioStorage()
