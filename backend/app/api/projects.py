import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.config import get_settings
from app.database.models import Project, Requirement, RequirementImport, User
from app.db import get_session
from app.domain.importing import rebuild_fragments
from app.errors import FORBIDDEN, NOT_FOUND, ApiError
from app.repositories import projects
from app.services.access import audit, require_project, role_for

router = APIRouter(tags=["projects"])


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)


class RequirementIn(BaseModel):
    base_requirement_id: uuid.UUID | None = None
    raw_text: str = Field(min_length=1)
    source_import_id: uuid.UUID | None = None


class ProjectOut(BaseModel):
    feature_capabilities: dict[str, bool] = Field(
        default_factory=lambda: {"process_graph": True, "fix_proposals": True}
    )
    owner_id: str
    my_role: str
    current_requirement_id: str | None
    permissions: dict[str, bool]
    id: str
    name: str
    description: str | None
    created_at: str
    updated_at: str


class RequirementOut(BaseModel):
    parent_requirement_id: str | None = None
    restored_from_id: str | None = None
    origin: str = "UNKNOWN"
    text_sha256: str | None = None
    created_by: dict[str, Any] | None = None
    id: str
    project_id: str
    version: int
    raw_text: str
    is_current: bool
    created_at: str
    source_import_id: str | None = None
    source_modified: bool = False
    fragments: list[dict[str, Any]] = Field(default_factory=list)


async def _project_out(project: Project, session: AsyncSession, user: User) -> ProjectOut:
    role = await role_for(session, project, user.id)
    current = await projects.current_requirement(session, project.id)
    return ProjectOut(
        owner_id=str(project.owner_id),
        my_role=role,
        current_requirement_id=str(current.id) if current else None,
        permissions={
            "read": True,
            "edit_project": role == "OWNER",
            "manage_members": role == "OWNER",
            "edit_requirements": role != "VIEWER",
            "run_analysis": role != "VIEWER",
            "cancel_analysis": role != "VIEWER",
            "download_files": True,
        },
        id=str(project.id),
        name=project.name,
        description=project.description,
        created_at=project.created_at.isoformat(),
        updated_at=project.updated_at.isoformat(),
    )


async def _requirement_out(requirement: Requirement, session: AsyncSession) -> RequirementOut:
    author = await session.get(User, requirement.created_by) if requirement.created_by else None
    return RequirementOut(
        id=str(requirement.id),
        project_id=str(requirement.project_id),
        version=requirement.version,
        parent_requirement_id=str(requirement.parent_requirement_id)
        if requirement.parent_requirement_id
        else None,
        restored_from_id=str(requirement.restored_from_id)
        if requirement.restored_from_id
        else None,
        origin=requirement.origin,
        created_by={"id": str(author.id), "display_name": author.display_name} if author else None,
        text_sha256=requirement.text_sha256,
        raw_text=requirement.raw_text,
        is_current=requirement.is_current,
        created_at=requirement.created_at.isoformat(),
        source_import_id=str(requirement.source_import_id)
        if requirement.source_import_id
        else None,
        source_modified=requirement.source_modified,
        fragments=requirement.fragments or [],
    )


async def _owned_project(session: AsyncSession, project_id: uuid.UUID, user: User) -> Project:
    """Read access for owner and members."""
    return await require_project(session, project_id, user.id)


async def _assert_project_exists(session: AsyncSession, project_id: uuid.UUID) -> None:
    statement = select(Project.id).where(Project.id == project_id)
    if await session.scalar(statement) is None:
        raise ApiError(404, NOT_FOUND, "Проект не найден")


@router.get("/projects")
async def list_projects(
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
) -> dict[str, list[ProjectOut]]:
    """Проекты текущего пользователя."""
    owned = await projects.list_for_owner(session, user.id)
    return {"items": [await _project_out(item, session, user) for item in owned]}


@router.post("/projects", status_code=status.HTTP_201_CREATED, response_model=ProjectOut)
async def create_project(
    payload: ProjectIn,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
) -> ProjectOut:
    """Создать проект от имени текущего пользователя."""
    created = await projects.create(
        session,
        owner_id=user.id,
        name=payload.name,
        description=payload.description,
    )
    return await _project_out(created, session, user)


@router.get("/projects/{project_id}", response_model=ProjectOut)
async def get_project(
    project_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
) -> ProjectOut:
    """Проект по id: чужой — 403, несуществующий — 404."""
    return await _project_out(await _owned_project(session, project_id, user), session, user)


@router.patch("/projects/{project_id}", response_model=ProjectOut)
async def update_project(
    project_id: uuid.UUID,
    payload: ProjectIn,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
) -> ProjectOut:
    """Переименовать проект и тронуть updated_at."""
    await require_project(session, project_id, user.id, "owner", lock=True)
    updated = await projects.update(
        session,
        project_id,
        user.id,
        name=payload.name,
        description=payload.description,
    )
    if updated is None:
        raise ApiError(403, FORBIDDEN, "Проект принадлежит другому пользователю")
    return await _project_out(updated, session, user)


@router.get("/projects/{project_id}/requirements")
async def list_requirements(
    project_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    before: Annotated[int | None, Query(ge=1)] = None,
) -> dict[str, Any]:
    """Версии требований по убыванию номера."""
    await _owned_project(session, project_id, user)
    listed = await projects.list_requirements(
        session, project_id, user.id, limit=limit + 1, before=before
    )
    return {
        "items": [await _requirement_out(item, session) for item in listed[:limit]],
        "next_cursor": str(listed[limit - 1].version) if len(listed) > limit else None,
    }


@router.post(
    "/projects/{project_id}/requirements",
    status_code=status.HTTP_201_CREATED,
    response_model=RequirementOut,
)
async def add_requirement(
    project_id: uuid.UUID,
    payload: RequirementIn,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
) -> RequirementOut:
    """Новая версия требования; прежние остаются неизменными."""
    await require_project(session, project_id, user.id, "write", lock=True)
    if not payload.raw_text.strip():
        raise ApiError(422, "VALIDATION_ERROR", "Текст требования не должен быть пустым")
    if len(payload.raw_text) > get_settings().import_max_text_chars:
        raise ApiError(422, "TEXT_TOO_LARGE", "Текст требования превышает лимит")
    source = None
    if payload.source_import_id is not None:
        source = await session.get(RequirementImport, payload.source_import_id)
        if source is None or source.project_id != project_id:
            raise ApiError(404, NOT_FOUND, "Импорт не найден в этом проекте")
    modified = source is not None and payload.raw_text != source.raw_text
    fragments = (
        source.fragments
        if source is not None and not modified
        else [part.model_dump() for part in rebuild_fragments(payload.raw_text)]
    )
    created = await projects.add_requirement_version(
        session,
        project_id,
        raw_text=payload.raw_text,
        base_requirement_id=payload.base_requirement_id,
        origin="IMPORT" if source else "MANUAL",
        created_by=user.id,
        source_import_id=source.id if source else None,
        source_modified=modified,
        fragments=fragments,
    )
    if created is None:
        raise ApiError(404, NOT_FOUND, "Проект не найден")
    if created.id == payload.base_requirement_id:
        response.status_code = 200
    if created.id != payload.base_requirement_id:
        audit(session, project_id, user.id, "requirement.created", created.id)
    return await _requirement_out(created, session)


@router.get("/requirements/{requirement_id}", response_model=RequirementOut)
async def get_requirement(
    requirement_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
) -> RequirementOut:
    """Версия требования по id."""
    requirement = await projects.get_requirement_for_owner(session, requirement_id, user.id)
    if requirement is not None:
        return await _requirement_out(requirement, session)
    await _assert_requirement_exists(session, requirement_id)
    raise ApiError(403, FORBIDDEN, "Требование принадлежит другому пользователю")


async def _assert_requirement_exists(session: AsyncSession, requirement_id: uuid.UUID) -> None:
    statement = select(Requirement.id).where(Requirement.id == requirement_id)
    if await session.scalar(statement) is None:
        raise ApiError(404, NOT_FOUND, "Требование не найдено")


class RestoreIn(BaseModel):
    base_requirement_id: uuid.UUID | None


@router.post(
    "/projects/{project_id}/requirements/{requirement_id}/restore",
    status_code=201,
    response_model=RequirementOut,
)
async def restore_requirement(
    project_id: uuid.UUID,
    requirement_id: uuid.UUID,
    payload: RestoreIn,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
) -> RequirementOut:
    """Восстановить исторический текст новой версией с проверкой базы."""
    await require_project(session, project_id, user.id, "write", lock=True)
    source = await session.get(Requirement, requirement_id)
    if source is None or source.project_id != project_id:
        raise ApiError(404, NOT_FOUND, "Версия не найдена в этом проекте")
    created = await projects.add_requirement_version(
        session,
        project_id,
        raw_text=source.raw_text,
        created_by=user.id,
        base_requirement_id=payload.base_requirement_id,
        origin="RESTORE",
        restored_from_id=source.id,
        source_import_id=source.source_import_id,
        source_modified=source.source_modified,
        fragments=source.fragments,
    )
    if created is None:
        raise ApiError(404, NOT_FOUND, "Проект не найден")
    if created.id == payload.base_requirement_id:
        response.status_code = 200
    if created.id != payload.base_requirement_id:
        audit(session, project_id, user.id, "requirement.restored", created.id)
    return await _requirement_out(created, session)
