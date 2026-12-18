"""DocumentStoragePort adapters: Local filesystem and S3/MinIO object storage."""

from __future__ import annotations

from pathlib import Path
from typing import Any


class LocalDocumentStorage:
    """Stores invoice blobs safely under a constrained local root directory."""

    def __init__(self, root_dir: Path) -> None:
        self.root_dir = root_dir.resolve()
        self.root_dir.mkdir(parents=True, exist_ok=True)

    def _resolve_key(self, object_key: str) -> Path:
        clean = object_key.lstrip("/\\")
        target = (self.root_dir / clean).resolve()
        if not str(target).startswith(str(self.root_dir)):
            raise ValueError("Invalid object key path traversal attempt.")
        return target

    def put_bytes(self, object_key: str, data: bytes, content_type: str = "application/pdf") -> str:
        target = self._resolve_key(object_key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return object_key

    def get_bytes(self, object_key: str) -> bytes:
        target = self._resolve_key(object_key)
        return target.read_bytes()

    def exists(self, object_key: str) -> bool:
        return self._resolve_key(object_key).exists()


class S3DocumentStorage:
    """S3 / MinIO DocumentStoragePort adapter using boto3 with SSE-S3/KMS support."""

    def __init__(
        self,
        bucket: str,
        endpoint_url: str = "",
        region_name: str = "us-east-1",
        access_key: str = "",
        secret_key: str = "",
    ) -> None:
        import boto3

        kwargs: dict[str, Any] = {"region_name": region_name}
        if endpoint_url:
            kwargs["endpoint_url"] = endpoint_url
        if access_key and secret_key:
            kwargs["aws_access_key_id"] = access_key
            kwargs["aws_secret_access_key"] = secret_key
        self.bucket = bucket
        self.client = boto3.client("s3", **kwargs)

    def put_bytes(self, object_key: str, data: bytes, content_type: str = "application/pdf") -> str:
        self.client.put_object(
            Bucket=self.bucket,
            Key=object_key,
            Body=data,
            ContentType=content_type,
            ServerSideEncryption="AES256",
        )
        return object_key

    def get_bytes(self, object_key: str) -> bytes:
        resp = self.client.get_object(Bucket=self.bucket, Key=object_key)
        return bytes(resp["Body"].read())

    def exists(self, object_key: str) -> bool:
        try:
            self.client.head_object(Bucket=self.bucket, Key=object_key)
            return True
        except Exception:
            return False
