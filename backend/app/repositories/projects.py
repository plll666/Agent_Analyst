import hashlib
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy import update as sql_update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import Project, Requirement
from app.domain.importing import rebuild_fragments
from app.errors import ApiError
from app.services.access import accessible_projects


async def create(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    name: str,
    description: str | None = None,
) -> Project:
    """Создать проект. Владелец известен на момент создания и не меняется."""
    now = datetime.now().astimezone()
    project = Project(
        id=uuid.uuid4(),
        owner_id=owner_id,
        name=name,
        description=description,
        created_at=now,
        updated_at=now,
    )
    session.add(project)
    await session.flush()
    return project


async def list_for_owner(session: AsyncSession, owner_id: uuid.UUID) -> list[Project]:
    """Проекты владельца, свежие сверху: так фронт рисует список без пересортировки."""
    statement = (
        select(Project)
        .where(accessible_projects(owner_id))
        .order_by(Project.updated_at.desc(), Project.name.asc())
    )
    return list(await session.scalars(statement))


async def get_for_owner(
    session: AsyncSession, project_id: uuid.UUID, owner_id: uuid.UUID
) -> Project | None:
    """Проект по id и владельцу; ``None`` означает и «нет», и «чужой»."""
    statement = select(Project).where(Project.id == project_id, accessible_projects(owner_id))
    return await session.scalar(statement)


async def update(
    session: AsyncSession,
    project_id: uuid.UUID,
    owner_id: uuid.UUID,
    *,
    name: str,
    description: str | None,
) -> Project | None:
    """Обновить имя и описание, тронув ``updated_at``."""
    project = await get_for_owner(session, project_id, owner_id)
    if project is None or project.owner_id != owner_id:
        return None
    project.name = name
    project.description = description
    project.updated_at = datetime.now().astimezone()
    await session.flush()
    return project


async def delete(session: AsyncSession, project_id: uuid.UUID, owner_id: uuid.UUID) -> bool:
    """Удалить проект вместе с требованиями, моделями и прогонами."""
    project = await get_for_owner(session, project_id, owner_id)
    if project is None or project.owner_id != owner_id:
        return False
    await session.delete(project)
    await session.flush()
    return True


async def add_requirement_version(
    session: AsyncSession,
    project_id: uuid.UUID,
    *,
    raw_text: str,
    created_by: uuid.UUID | None = None,
    source_import_id: uuid.UUID | None = None,
    source_modified: bool = False,
    fragments: list[dict[str, Any]] | None = None,
    base_requirement_id: uuid.UUID | None = None,
    origin: str = "MANUAL",
    restored_from_id: uuid.UUID | None = None,
) -> Requirement | None:
    """Добавить версию требования и сделать её текущей.

    Блокировка проекта сериализует проверку базовой версии и выдачу номера.
    Ограничения БД дополнительно защищают уникальность номера и текущей версии.
    """
    locked = await session.scalar(select(Project).where(Project.id == project_id).with_for_update())
    if locked is None:
        return None

    previous = await current_requirement(session, project_id)
    if (previous.id if previous else None) != base_requirement_id:
        raise ApiError(
            409,
            "REQUIREMENT_VERSION_CONFLICT",
            "Требования уже изменены другим участником",
            {
                "current_requirement_id": str(previous.id) if previous else None,
                "current_version": previous.version if previous else None,
            },
        )
    if previous and previous.raw_text == raw_text and previous.source_import_id == source_import_id:
        return previous
    current = await session.scalar(
        select(func.max(Requirement.version)).where(Requirement.project_id == project_id)
    )
    next_version = (current or 0) + 1

    await session.execute(
        sql_update(Requirement)
        .where(Requirement.project_id == project_id, Requirement.is_current.is_(True))
        .values(is_current=False)
    )
    requirement = Requirement(
        id=uuid.uuid4(),
        project_id=project_id,
        version=next_version,
        parent_requirement_id=previous.id if previous else None,
        origin=origin,
        restored_from_id=restored_from_id,
        text_sha256=hashlib.sha256(raw_text.encode("utf-8")).hexdigest(),
        raw_text=raw_text,
        source_import_id=source_import_id,
        source_modified=source_modified,
        fragments=fragments
        if fragments is not None
        else [item.model_dump() for item in rebuild_fragments(raw_text)],
        is_current=True,
        created_by=created_by,
        created_at=datetime.now().astimezone(),
    )
    session.add(requirement)
    await session.flush()
    return requirement


async def list_requirements(
    session: AsyncSession,
    project_id: uuid.UUID,
    owner_id: uuid.UUID,
    *,
    limit: int = 50,
    before: int | None = None,
) -> list[Requirement]:
    """Версии требований по убыванию номера."""
    statement = (
        select(Requirement)
        .join(Project, Project.id == Requirement.project_id)
        .where(Requirement.project_id == project_id, accessible_projects(owner_id))
        .order_by(Requirement.version.desc())
        .limit(limit)
    )
    if before is not None:
        statement = statement.where(Requirement.version < before)
    return list(await session.scalars(statement))


async def current_requirement(session: AsyncSession, project_id: uuid.UUID) -> Requirement | None:
    """Текущая версия требования проекта.

    Args:
        session: Открытая сессия.
        project_id: Проект.

    Returns:
        Текущая версия либо ``None``, если требований ещё нет.
    """
    statement = select(Requirement).where(
        Requirement.project_id == project_id, Requirement.is_current.is_(True)
    )
    return await session.scalar(statement)


async def get_requirement_for_owner(
    session: AsyncSession, requirement_id: uuid.UUID, owner_id: uuid.UUID
) -> Requirement | None:
    """Версия требования по id и владельцу проекта."""
    statement = (
        select(Requirement)
        .join(Project, Project.id == Requirement.project_id)
        .where(Requirement.id == requirement_id, accessible_projects(owner_id))
    )
    return await session.scalar(statement)
