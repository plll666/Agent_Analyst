"""Authorized artifact metadata, text preview and downloads."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any, BinaryIO
from urllib.parse import quote

from fastapi import APIRouter, Depends, Response
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database.models import Artifact, User, Verification
from app.db import get_session
from app.errors import ApiError
from app.services.access import require_project
from app.services.storage import ObjectMissingError, StorageUnavailableError, verified_file

router = APIRouter(tags=["artifacts"])
Session = Annotated[AsyncSession, Depends(get_session)]
Actor = Annotated[User, Depends(get_current_user)]
PREVIEW_LIMIT = 256 * 1024


async def owned_run(
    session: Session, project_id: uuid.UUID, verification_id: uuid.UUID, user: Actor
) -> None:
    """Verify run belongs to an accessible project."""
    await require_project(session, project_id, user.id)
    run = await session.get(Verification, verification_id)
    if run is None or run.project_id != project_id:
        raise ApiError(404, "NOT_FOUND", "Прогон не найден в этом проекте")


async def owned_artifact(
    session: Session,
    project_id: uuid.UUID,
    verification_id: uuid.UUID,
    artifact_id: uuid.UUID,
    user: Actor,
) -> Artifact:
    """Resolve exact artifact within its run."""
    await owned_run(session, project_id, verification_id, user)
    artifact = await session.get(Artifact, artifact_id)
    if (
        artifact is None
        or artifact.project_id != project_id
        or artifact.verification_id != verification_id
    ):
        raise ApiError(404, "NOT_FOUND", "Артефакт не найден в этом прогоне")
    return artifact


async def content(record: Artifact) -> BinaryIO:
    """Read verified file or return safe storage error."""
    try:
        return await asyncio.to_thread(
            verified_file, record.storage_uri, record.sha256, record.size_bytes
        )
    except ObjectMissingError as error:
        raise ApiError(410, "ARTIFACT_UNAVAILABLE", "Файл артефакта утрачен") from error
    except StorageUnavailableError as error:
        raise ApiError(503, "STORAGE_UNAVAILABLE", "Хранилище временно недоступно") from error


@router.get("/projects/{project_id}/verifications/{verification_id}/artifacts")
async def list_artifacts(
    project_id: uuid.UUID, verification_id: uuid.UUID, session: Session, user: Actor
) -> dict[str, Any]:
    """List historical metadata without requiring S3 availability."""
    await owned_run(session, project_id, verification_id, user)
    rows = await session.scalars(
        select(Artifact)
        .where(Artifact.verification_id == verification_id, Artifact.project_id == project_id)
        .order_by(Artifact.created_at, Artifact.id)
    )
    return {
        "items": [
            {
                "id": str(a.id),
                "verification_id": str(a.verification_id),
                "model_version_id": str(a.model_version_id) if a.model_version_id else None,
                "build_index": a.build_index,
                "property_id": a.property_id,
                "kind": a.kind,
                "filename": a.filename or f"{a.id}.txt",
                "content_type": a.content_type,
                "size_bytes": a.size_bytes,
                "sha256": a.sha256,
                "created_at": a.created_at.isoformat(),
                "availability": "UNKNOWN",
            }
            for a in rows
        ]
    }


@router.get(
    "/projects/{project_id}/verifications/{verification_id}/artifacts/{artifact_id}/content"
)
async def preview(
    project_id: uuid.UUID,
    verification_id: uuid.UUID,
    artifact_id: uuid.UUID,
    session: Session,
    user: Actor,
) -> dict[str, Any]:
    """Return bounded UTF-8 preview with a complete-file integrity check."""
    record = await owned_artifact(session, project_id, verification_id, artifact_id, user)
    spool = await content(record)
    try:
        data = await asyncio.to_thread(spool.read, PREVIEW_LIMIT + 4)
    finally:
        spool.close()
    try:
        text = (
            data.decode("utf-8")
            if record.size_bytes <= PREVIEW_LIMIT
            else data[:PREVIEW_LIMIT].decode("utf-8", errors="ignore")
        )
    except UnicodeDecodeError as error:
        raise ApiError(
            503, "STORAGE_UNAVAILABLE", "Артефакт содержит некорректный текст"
        ) from error
    if record.size_bytes > PREVIEW_LIMIT:
        text = data[:PREVIEW_LIMIT].decode("utf-8", errors="ignore")
    return {
        "artifact_id": str(record.id),
        "text": text,
        "truncated": record.size_bytes > PREVIEW_LIMIT,
        "preview_limit_bytes": PREVIEW_LIMIT,
    }


@router.get("/projects/{project_id}/verifications/{verification_id}/artifacts/{artifact_id}/file")
async def download(
    project_id: uuid.UUID,
    verification_id: uuid.UUID,
    artifact_id: uuid.UUID,
    session: Session,
    user: Actor,
) -> Response:
    """Download original bytes after current project authorization."""
    record = await owned_artifact(session, project_id, verification_id, artifact_id, user)
    spool = await content(record)

    async def chunks() -> AsyncIterator[bytes]:
        try:
            while block := await asyncio.to_thread(spool.read, 65536):
                yield block
        finally:
            spool.close()

    filename = quote(record.filename or str(record.id))
    return StreamingResponse(
        chunks(),
        media_type=record.content_type,
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
        },
    )
