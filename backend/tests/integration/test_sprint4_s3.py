"""Explicit opt-in integration with real MinIO, no public objects."""

import asyncio
import os
import uuid

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.database.models import RequirementImport
from app.services.storage import ObjectMissingError, S3ObjectStore

pytestmark = pytest.mark.integration


async def test_real_minio_import_and_integrity(
    registered: httpx.AsyncClient, session: AsyncSession, monkeypatch
) -> None:
    endpoint = os.environ.get("TEST_S3_ENDPOINT_URL")
    if not endpoint:
        pytest.skip("Set TEST_S3_ENDPOINT_URL and test-only S3 credentials")
    bucket = "sprint4-test-" + uuid.uuid4().hex
    monkeypatch.setenv("STORAGE_BACKEND", "s3")
    monkeypatch.setenv("S3_ENDPOINT_URL", endpoint)
    monkeypatch.setenv("S3_BUCKET", bucket)
    get_settings.cache_clear()
    store = S3ObjectStore(get_settings())
    await asyncio.to_thread(store.client.create_bucket, Bucket=bucket)
    try:
        project = (await registered.post("/api/projects", json={"name": "S3"})).json()
        base = f"/api/projects/{project['id']}/requirement-imports"
        data = "Правило 😀".encode()
        imported = await registered.post(base, files={"file": ("rules.txt", data, "text/plain")})
        assert imported.status_code == 201, imported.text
        record = await session.get(RequirementImport, uuid.UUID(imported.json()["id"]))
        assert record.storage_uri.startswith(f"s3://{bucket}/projects/")
        assert "storage_uri" not in imported.json()
        download = await registered.get(f"{base}/{record.id}/file")
        assert download.content == data
        key = record.storage_uri.split(f"s3://{bucket}/", 1)[1]
        uri, digest, size = record.storage_uri, record.sha256, record.size_bytes
        async with httpx.AsyncClient() as anonymous:
            assert (await anonymous.get(f"{endpoint}/{bucket}/{key}")).status_code == 403
        assert await asyncio.to_thread(store.put, key, data) == record.storage_uri
        await asyncio.to_thread(store.client.delete_object, Bucket=bucket, Key=key)
        assert (await registered.get(f"{base}/{record.id}/file")).status_code == 410
        with pytest.raises(ObjectMissingError):
            await asyncio.to_thread(
                store.read, uri, digest, size
            )
    finally:
        await asyncio.to_thread(store.client.delete_bucket, Bucket=bucket)
        get_settings.cache_clear()
