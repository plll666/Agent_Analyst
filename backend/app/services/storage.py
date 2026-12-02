"""Private immutable object storage shared by API and workers."""

import hashlib
import uuid
from pathlib import Path
from typing import BinaryIO, Protocol, cast
from urllib.parse import urlparse

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.config import Settings, get_settings
from app.services.diagnostics import event


class StorageUnavailableError(Exception):
    """Storage failed or object integrity could not be confirmed."""


class ObjectMissingError(Exception):
    """Storage confirmed that an object does not exist."""


class ObjectStore(Protocol):
    def put(self, key: str, data: bytes) -> str:
        """Save immutable bytes and return an internal URI."""
        ...

    def read(self, uri: str, sha256: str, size: int) -> bytes:
        """Read and verify object bytes."""
        ...


def verify(data: bytes, sha256: str, size: int) -> bytes:
    """Reject missing/truncated/corrupt content instead of returning empty text."""
    if len(data) != size or hashlib.sha256(data).hexdigest() != sha256:
        raise StorageUnavailableError("Object integrity check failed")
    return data


class LocalObjectStore:
    """Explicit isolated-test backend; legacy local reads also use integrity checks."""

    def __init__(self, root: Path):
        self.root = root.resolve()

    def put(self, key: str, data: bytes) -> str:
        target = (self.root / key).resolve()
        if not target.is_relative_to(self.root):
            raise StorageUnavailableError("Invalid storage key")
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with target.open("xb") as stream:
                stream.write(data)
        except FileExistsError:
            verify(target.read_bytes(), hashlib.sha256(data).hexdigest(), len(data))
        return str(target)

    def read(self, uri: str, sha256: str, size: int) -> bytes:
        try:
            return verify(Path(uri).read_bytes(), sha256, size)
        except FileNotFoundError as error:
            raise ObjectMissingError from error
        except OSError as error:
            raise StorageUnavailableError from error


class S3ObjectStore:
    """S3 conditional writes with bounded SDK retries and private API reads."""

    def __init__(self, settings: Settings):
        self.bucket = settings.s3_bucket
        self.client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url,
            region_name=settings.s3_region,
            aws_access_key_id=settings.s3_access_key_id,
            aws_secret_access_key=settings.s3_secret_access_key,
            aws_session_token=settings.s3_session_token,
            config=Config(
                connect_timeout=settings.s3_connect_timeout_seconds,
                read_timeout=settings.s3_read_timeout_seconds,
                retries={"mode": "standard", "total_max_attempts": settings.s3_max_attempts},
                s3={"addressing_style": settings.s3_addressing_style},
            ),
        )

    def put(self, key: str, data: bytes) -> str:
        operation_id = str(uuid.uuid4())
        event(
            "storage.put.started",
            dependency="s3",
            storage_operation_id=operation_id,
            size_bytes=len(data),
        )
        digest = hashlib.sha256(data).hexdigest()
        uri = f"s3://{self.bucket}/{key}"
        try:
            self.client.put_object(
                Bucket=self.bucket, Key=key, Body=data, Metadata={"sha256": digest}, IfNoneMatch="*"
            )
        except (BotoCoreError, ClientError) as error:
            # A timeout may follow a successful write. Confirm bytes before reporting success.
            try:
                self.read(uri, digest, len(data))
                event("storage.put.confirmed", dependency="s3", storage_operation_id=operation_id)
                return uri
            except (StorageUnavailableError, ObjectMissingError):
                raise StorageUnavailableError("Object upload failed") from error
        try:
            head = self.client.head_object(Bucket=self.bucket, Key=key)
            if (
                head["ContentLength"] != len(data)
                or head.get("Metadata", {}).get("sha256") != digest
            ):
                raise StorageUnavailableError("Object metadata mismatch")
        except (BotoCoreError, ClientError) as error:
            raise StorageUnavailableError("Object verification failed") from error
        event("storage.put.confirmed", dependency="s3", storage_operation_id=operation_id)
        return uri

    def read(self, uri: str, sha256: str, size: int) -> bytes:
        parsed = urlparse(uri)
        if parsed.scheme != "s3" or parsed.netloc != self.bucket:
            raise StorageUnavailableError("Unexpected storage location")
        try:
            response = self.client.get_object(Bucket=self.bucket, Key=parsed.path.lstrip("/"))
            body = response["Body"]
            try:
                data = body.read(size + 1)
            finally:
                body.close()
            return verify(data, sha256, size)
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") in {"NoSuchKey", "404", "NotFound"}:
                raise ObjectMissingError from error
            raise StorageUnavailableError("Object read failed") from error
        except BotoCoreError as error:
            raise StorageUnavailableError("Object read failed") from error


def object_store() -> ObjectStore:
    """Select configured backend; never silently fall back from S3 to disk."""
    settings = get_settings()
    if settings.storage_backend == "local":
        return LocalObjectStore(Path(settings.import_storage_dir))
    if settings.storage_backend != "s3":
        raise StorageUnavailableError("Unknown storage backend")
    return S3ObjectStore(settings)


def read_object(uri: str, sha256: str, size: int) -> bytes:
    """Allow legacy local references during controlled migration to S3."""
    if uri.startswith("s3://"):
        return object_store().read(uri, sha256, size)
    return LocalObjectStore(Path(get_settings().import_storage_dir)).read(uri, sha256, size)


def verified_file(uri: str, sha256: str, size: int) -> BinaryIO:
    """Spool and verify a download with bounded RAM before serving any bytes."""
    import tempfile

    operation_id = str(uuid.uuid4())
    event(
        "storage.read.started",
        dependency="s3" if uri.startswith("s3://") else "local",
        storage_operation_id=operation_id,
        size_bytes=size,
    )
    target = tempfile.TemporaryFile()  # noqa: SIM115 - ownership transferred to response
    source = None
    try:
        if uri.startswith("s3://"):
            store = object_store()
            if not isinstance(store, S3ObjectStore):
                raise StorageUnavailableError("S3 reader unavailable")
            parsed = urlparse(uri)
            if parsed.netloc != store.bucket:
                raise StorageUnavailableError("Unexpected storage location")
            source = store.client.get_object(Bucket=store.bucket, Key=parsed.path.lstrip("/"))[
                "Body"
            ]
        else:
            source = Path(uri).open("rb")  # noqa: SIM115 - closed in finally
        digest = hashlib.sha256()
        total = 0
        while block := source.read(min(65536, max(1, size - total + 1))):
            total += len(block)
            if total > size:
                raise StorageUnavailableError("Object size mismatch")
            digest.update(block)
            target.write(block)
        if total != size or digest.hexdigest() != sha256:
            raise StorageUnavailableError("Object integrity check failed")
        target.seek(0)
        event("storage.read.verified", storage_operation_id=operation_id, size_bytes=total)
        return cast(BinaryIO, target)
    except (FileNotFoundError, ObjectMissingError) as error:
        target.close()
        raise ObjectMissingError from error
    except ClientError as error:
        target.close()
        if error.response.get("Error", {}).get("Code") in {"NoSuchKey", "404", "NotFound"}:
            raise ObjectMissingError from error
        raise StorageUnavailableError("Object read failed") from error
    except (BotoCoreError, OSError, StorageUnavailableError) as error:
        target.close()
        raise StorageUnavailableError("Object read failed") from error
    finally:
        if source is not None:
            source.close()
