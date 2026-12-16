"""Explicit local Compose bucket initialization; runtime does not create buckets."""

from urllib.parse import urlparse

from botocore.exceptions import ClientError

from app.config import get_settings
from app.services.storage import S3ObjectStore


def main() -> None:
    """Create local private bucket idempotently and remove public policy."""
    settings = get_settings()
    if urlparse(settings.s3_endpoint_url or "").hostname not in {"minio", "localhost", "127.0.0.1"}:
        # External buckets and policies belong to the operator, not Compose initialization.
        return
    store = S3ObjectStore(settings)
    try:
        store.client.head_bucket(Bucket=store.bucket)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") not in {"404", "NoSuchBucket", "NotFound"}:
            raise
        store.client.create_bucket(Bucket=store.bucket)
    store.client.delete_bucket_policy(Bucket=store.bucket)


if __name__ == "__main__":
    main()
