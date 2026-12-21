"""Импорт требования с предпросмотром до подтверждения."""

import asyncio
import hashlib
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, UploadFile
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.import_route import ImportRoute
from app.api.projects import _owned_project
from app.auth import get_current_user
from app.config import get_settings
from app.database.models import RequirementImport, User
from app.db import get_session
from app.domain.importing import FILE_TOO_LARGE, ImportFailure, detect_format, extract
from app.errors import NOT_FOUND, ApiError
from app.services.access import require_project
from app.services.pdf_import import extract_pdf_isolated
from app.services.storage import (
    ObjectMissingError,
    StorageUnavailableError,
    object_store,
    read_object,
)

router = APIRouter(tags=["requirement-imports"], route_class=ImportRoute)


def _out(record: RequirementImport) -> dict[str, Any]:
    return {
        "id": str(record.id),
        "project_id": str(record.project_id),
        "filename": record.filename,
        "format": record.format,
        "size_bytes": record.size_bytes,
        "sha256": record.sha256,
        "page_count": record.page_count,
        "extraction_version": record.extraction_version,
        "created_by": str(record.created_by) if record.created_by else None,
        "raw_text": record.raw_text,
        "fragments": record.fragments,
        "warnings": record.warnings,
        "created_at": record.created_at.isoformat(),
    }


async def _get(
    session: AsyncSession, project_id: uuid.UUID, import_id: uuid.UUID
) -> RequirementImport:
    record = await session.get(RequirementImport, import_id)
    if record is None or record.project_id != project_id:
        raise ApiError(404, NOT_FOUND, "Импорт не найден в этом проекте")
    return record


@router.get("/projects/{project_id}/requirement-imports/capabilities")
async def capabilities(
    project_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
) -> dict[str, Any]:
    """Вернуть фактические ограничения импорта для проекта."""
    await _owned_project(session, project_id, user)
    settings = get_settings()
    return {
        "formats": ["txt", "docx", "pdf"],
        "pdf": {
            "text_layer_only": True,
            "max_pages": settings.pdf_max_pages,
            "timeout_seconds": settings.pdf_timeout_seconds,
        },
        "max_file_bytes": settings.import_max_file_bytes,
        "max_text_chars": settings.import_max_text_chars,
        "txt_encoding": settings.import_txt_encoding,
    }


@router.post("/projects/{project_id}/requirement-imports", status_code=201)
async def upload_import(
    project_id: uuid.UUID,
    file: Annotated[UploadFile, File()],
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
) -> dict[str, Any]:
    """Извлечь текст файла и сохранить предпросмотр."""
    await require_project(session, project_id, user.id, "write", lock=True)
    settings = get_settings()
    filename = Path(file.filename or "").name
    try:
        file_format = detect_format(filename)
        data = await file.read(settings.import_max_file_bytes + 1)
        if len(data) > settings.import_max_file_bytes:
            raise ImportFailure(FILE_TOO_LARGE, "Файл превышает допустимый размер")
        if file_format == "pdf":
            extracted = await extract_pdf_isolated(
                data,
                max_pages=settings.pdf_max_pages,
                max_chars=settings.import_max_text_chars,
                timeout_seconds=settings.pdf_timeout_seconds,
            )
        else:
            extracted = await asyncio.to_thread(
                extract,
                file_format,
                data,
                max_text_chars=settings.import_max_text_chars,
                max_unpacked_bytes=settings.import_max_unpacked_bytes,
                max_archive_entries=settings.import_max_archive_entries,
            )

    except ImportFailure as error:
        code = (
            413 if error.code == FILE_TOO_LARGE else 503 if error.code == "IMPORT_TIMEOUT" else 422
        )
        raise ApiError(code, error.code, error.message) from error

    import_id = uuid.uuid4()
    try:
        uri = await asyncio.to_thread(
            lambda: object_store().put(f"projects/{project_id}/imports/{import_id}/source", data)
        )
    except StorageUnavailableError as error:
        raise ApiError(503, "STORAGE_UNAVAILABLE", "Хранилище временно недоступно") from error
    record = RequirementImport(
        id=import_id,
        project_id=project_id,
        filename=filename,
        format=file_format,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        raw_text=extracted.raw_text,
        page_count=extracted.page_count,
        extraction_version=extracted.extraction_version,
        fragments=[fragment.model_dump() for fragment in extracted.fragments],
        warnings=[warning.model_dump() for warning in extracted.warnings],
        storage_uri=uri,
        created_by=user.id,
        created_at=datetime.now(UTC),
    )
    session.add(record)
    # Failed DB commits may leave an orphan object for a separate guarded cleanup.
    await session.commit()
    return _out(record)


@router.get("/projects/{project_id}/requirement-imports/{import_id}")
async def get_import(
    project_id: uuid.UUID,
    import_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
) -> dict[str, Any]:
    """Получить сохранённый предпросмотр импорта."""
    await _owned_project(session, project_id, user)
    return _out(await _get(session, project_id, import_id))


@router.get("/projects/{project_id}/requirement-imports/{import_id}/file")
async def get_file(
    project_id: uuid.UUID,
    import_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
) -> Response:
    """Скачать исходный файл владельцу проекта."""
    await _owned_project(session, project_id, user)
    record = await _get(session, project_id, import_id)
    try:
        data = await asyncio.to_thread(
            read_object, record.storage_uri, record.sha256, record.size_bytes
        )
    except ObjectMissingError as error:
        raise ApiError(410, "SOURCE_FILE_UNAVAILABLE", "Исходный файл утрачен") from error
    except StorageUnavailableError as error:
        raise ApiError(503, "STORAGE_UNAVAILABLE", "Хранилище временно недоступно") from error
    return Response(
        data,
        media_type="application/octet-stream",
        headers={
            "Cache-Control": "private, no-store",
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(record.filename)}",
        },
    )
