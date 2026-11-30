"""Artifact access, previews, integrity and missing objects."""

import hashlib
import uuid

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import Artifact, Verification

pytestmark = pytest.mark.integration


async def test_artifact_preview_download_missing_and_corrupt(
    registered: httpx.AsyncClient, session: AsyncSession, tmp_path
) -> None:
    project = (await registered.post("/api/projects", json={"name": "Artifacts"})).json()
    run_id, artifact_id = uuid.uuid4(), uuid.uuid4()
    data = ("Я😀" * 60000).encode()
    path = tmp_path / "artifact.tla"
    path.write_bytes(data)
    session.add(
        Verification(
            id=run_id,
            project_id=uuid.UUID(project["id"]),
            status="ENGINE_ERROR",
            execution_status="FAILED",
            engine="TLC",
            business_summary="Test",
        )
    )
    await session.flush()
    session.add(
        Artifact(
            id=artifact_id,
            project_id=uuid.UUID(project["id"]),
            verification_id=run_id,
            kind="tla_spec",
            storage_uri=str(path),
            sha256=hashlib.sha256(data).hexdigest(),
            size_bytes=len(data),
            filename="Spec.tla",
            build_index=0,
            property_id="P1",
        )
    )
    await session.flush()
    base = f"/api/projects/{project['id']}/verifications/{run_id}/artifacts"
    listing = await registered.get(base)
    assert listing.status_code == 200, listing.text
    assert listing.json()["items"][0]["property_id"] == "P1"
    assert "storage_uri" not in listing.json()["items"][0]
    preview = await registered.get(f"{base}/{artifact_id}/content")
    assert preview.status_code == 200, preview.text
    assert preview.json()["truncated"]
    assert "�" not in preview.json()["text"]
    downloaded = await registered.get(f"{base}/{artifact_id}/file")
    assert downloaded.content == data
    assert downloaded.headers["cache-control"] == "private, no-store"
    assert downloaded.headers["x-content-type-options"] == "nosniff"
    other = (await registered.post("/api/projects", json={"name": "Other"})).json()
    assert (
        await registered.get(f"/api/projects/{other['id']}/verifications/{run_id}/artifacts")
    ).status_code == 404
    path.write_bytes(b"Corrupted")
    assert (await registered.get(f"{base}/{artifact_id}/content")).status_code == 503
    path.unlink()
    assert (await registered.get(f"{base}/{artifact_id}/file")).status_code == 410
    assert (await registered.get(base)).status_code == 200
