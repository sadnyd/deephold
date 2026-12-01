"""Backblaze B2 through its S3 API: presigned PUT for uploads, HEAD to confirm, direct PUT.

Object keys follow design.md: `{env}/raw/{workspace}/{doc_id}/v{n}/{filename}` (env prefix per
AGENTS.md §9). The filename in the key is sanitised; the real name lives in the catalog.
"""

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from shared.config import Settings

PRESIGN_TTL_S = 900


def raw_key(env: str, workspace: str, doc_id: str, version: int, filename: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", filename).strip("._") or "file"
    return f"{env}/raw/{workspace}/{doc_id}/v{version}/{safe[:150]}"


@dataclass(frozen=True)
class PresignedPut:
    url: str
    headers: dict[str, str]  # the client must send exactly these headers
    expires_in: int


class BlobStore:
    def __init__(self, settings: Settings) -> None:
        missing = [
            name
            for name in ("b2_endpoint", "b2_bucket", "b2_key_id", "b2_application_key")
            if getattr(settings, name) is None
        ]
        if missing:
            raise RuntimeError("B2 not configured: " + ", ".join(missing))
        import boto3
        from botocore.config import Config

        endpoint = settings.b2_endpoint or ""
        if not endpoint.startswith("http"):
            endpoint = f"https://{endpoint}"
        key = settings.b2_application_key
        self.bucket = settings.b2_bucket or ""
        self._client: Any = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=settings.b2_key_id,
            aws_secret_access_key=key.get_secret_value() if key else None,
            config=Config(
                signature_version="s3v4",
                connect_timeout=10,
                read_timeout=60,
                retries={"max_attempts": 2},
                # B2 does not accept the newer default checksum headers.
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            ),
        )

    def presign_put(self, key: str, content_type: str, size: int) -> PresignedPut:
        url = self._client.generate_presigned_url(
            "put_object",
            Params={
                "Bucket": self.bucket,
                "Key": key,
                "ContentType": content_type,
                "ContentLength": size,
            },
            ExpiresIn=PRESIGN_TTL_S,
            HttpMethod="PUT",
        )
        return PresignedPut(
            url=str(url), headers={"Content-Type": content_type}, expires_in=PRESIGN_TTL_S
        )

    def presign_get(self, key: str, disposition: str, content_type: str, ttl: int) -> str:
        """Short-lived download link (D-042). The response headers are fixed by the signature:
        always an attachment, with the stored type."""
        url = self._client.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": self.bucket,
                "Key": key,
                "ResponseContentDisposition": disposition,
                "ResponseContentType": content_type,
            },
            ExpiresIn=ttl,
            HttpMethod="GET",
        )
        return str(url)

    def head_size(self, key: str) -> int | None:
        """Stored object size, or None when the object does not exist."""
        from botocore.exceptions import ClientError

        try:
            head = self._client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in {"404", "NoSuchKey", "NotFound"}:
                return None
            raise
        return int(head["ContentLength"])

    def download_to(self, key: str, dest: Path) -> None:
        """Stream an object to a local file (stage workers; never held in memory)."""
        self._client.download_file(self.bucket, key, str(dest))

    def put(self, key: str, body: bytes, content_type: str) -> None:
        self._client.put_object(Bucket=self.bucket, Key=key, Body=body, ContentType=content_type)
