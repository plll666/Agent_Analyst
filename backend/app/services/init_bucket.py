"""Explicit local Compose bucket initialization; runtime does not create buckets."""

from botocore.exceptions import ClientError

from app.config import get_settings
from app.services.storage import S3ObjectStore


def main() -> None:
    """Create local private bucket idempotently and remove public policy."""
    store = S3ObjectStore(get_settings())
    try:
        store.client.head_bucket(Bucket=store.bucket)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") not in {"404", "NoSuchBucket", "NotFound"}:
            raise
        store.client.create_bucket(Bucket=store.bucket)
    store.client.delete_bucket_policy(Bucket=store.bucket)


if __name__ == "__main__":
    main()
