"""Project authorization shared by HTTP and streaming readers."""

import uuid

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.database.models import Project, ProjectAction, ProjectMember
from app.errors import ApiError


def accessible_projects(user_id: uuid.UUID) -> ColumnElement[bool]:
    """SQL predicate without joins that could duplicate projects."""
    return or_(
        Project.owner_id == user_id,
        Project.id.in_(select(ProjectMember.project_id).where(ProjectMember.user_id == user_id)),
    )


async def role_for(session: AsyncSession, project: Project, user_id: uuid.UUID) -> str | None:
    """Resolve current role from database, including membership revocations."""
    if project.owner_id == user_id:
        return "OWNER"
    return await session.scalar(
        select(ProjectMember.role).where(
            ProjectMember.project_id == project.id, ProjectMember.user_id == user_id
        )
    )


async def require_project(
    session: AsyncSession,
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    permission: str = "read",
    *,
    lock: bool = False,
) -> Project:
    """Check project permission, optionally serializing mutations with member changes."""
    statement = (
        select(Project).where(Project.id == project_id).execution_options(populate_existing=True)
    )
    if lock:
        statement = statement.with_for_update()
    project = await session.scalar(statement)
    if project is None:
        raise ApiError(404, "NOT_FOUND", "Проект не найден")
    role = await role_for(session, project, user_id)
    if (
        role is None
        or (permission == "owner" and role != "OWNER")
        or (permission == "write" and role == "VIEWER")
    ):
        raise ApiError(403, "FORBIDDEN", "Недостаточно прав на проект")
    return project


def audit(
    session: AsyncSession,
    project_id: uuid.UUID,
    actor_id: uuid.UUID,
    action: str,
    entity_id: uuid.UUID,
) -> None:
    """Persist actor in the same transaction as the action."""
    session.add(
        ProjectAction(
            id=uuid.uuid4(),
            project_id=project_id,
            actor_id=actor_id,
            action=action,
            entity_id=entity_id,
        )
    )
