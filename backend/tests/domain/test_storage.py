"""Immutable object storage and distinction between missing and unavailable."""

import hashlib
import io

import pytest
from botocore.response import StreamingBody
from botocore.stub import Stubber

from app.config import Settings
from app.services.storage import LocalObjectStore, ObjectMissingError, S3ObjectStore, StorageUnavailableError


def test_local_immutable_and_corrupt(tmp_path) -> None:
    store = LocalObjectStore(tmp_path)
    data = "Rule 😀".encode()
    digest = hashlib.sha256(data).hexdigest()
    uri = store.put("safe/source", data)
    assert store.put("safe/source", data) == uri
    assert store.read(uri, digest, len(data)) == data
    with pytest.raises(StorageUnavailableError):
        store.put("safe/source", b"Other")
    with pytest.raises(StorageUnavailableError):
        store.put("../outside", b"No")
    with pytest.raises(StorageUnavailableError):
        store.read(uri, "0" * 64, len(data))
    with pytest.raises(ObjectMissingError):
        store.read(str(tmp_path / "missing"), digest, 1)


def s3_store():
    return S3ObjectStore(
        Settings(
            s3_endpoint_url="http://127.0.0.1:59000",
            s3_bucket="test",
            s3_access_key_id="test",
            s3_secret_access_key="test",
        )
    )


@pytest.mark.parametrize(
    ("code", "status", "expected"),
    [
        ("NoSuchKey", 404, ObjectMissingError),
        ("AccessDenied", 403, StorageUnavailableError),
        ("InternalError", 500, StorageUnavailableError),
    ],
)
def test_s3_read_errors(code, status, expected) -> None:
    store = s3_store()
    with Stubber(store.client) as stub:
        stub.add_client_error(
            "get_object",
            service_error_code=code,
            http_status_code=status,
            expected_params={"Bucket": "test", "Key": "key"},
        )
        with pytest.raises(expected):
            store.read("s3://test/key", "0" * 64, 10)


def test_s3_retry_confirms_same_object() -> None:
    store = s3_store()
    data = b"Immutable"
    digest = hashlib.sha256(data).hexdigest()
    with Stubber(store.client) as stub:
        stub.add_client_error(
            "put_object",
            service_error_code="PreconditionFailed",
            http_status_code=412,
            expected_params={
                "Bucket": "test",
                "Key": "key",
                "Body": data,
                "Metadata": {"sha256": digest},
                "IfNoneMatch": "*",
            },
        )
        stub.add_response(
            "get_object",
            {"Body": StreamingBody(io.BytesIO(data), len(data))},
            {"Bucket": "test", "Key": "key"},
        )
        assert store.put("key", data) == "s3://test/key"
