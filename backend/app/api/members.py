"""Project membership API."""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database.models import ProjectMember, User
from app.db import get_session
from app.errors import ApiError
from app.services.access import audit, require_project

router = APIRouter(tags=["members"])
Session = Annotated[AsyncSession, Depends(get_session)]
Actor = Annotated[User, Depends(get_current_user)]


class RoleIn(BaseModel):
    role: Literal["EDITOR", "VIEWER"]


class MemberIn(RoleIn):
    email: str = Field(min_length=3, max_length=255)


def member_out(user: User, role: str, joined_at: datetime | None = None) -> dict[str, Any]:
    """Serialize member without account secrets."""
    return {
        "user_id": str(user.id),
        "email": user.email,
        "display_name": user.display_name,
        "role": role,
        "joined_at": joined_at.isoformat() if joined_at else None,
    }


@router.get("/projects/{project_id}/members")
async def list_members(project_id: uuid.UUID, session: Session, user: Actor) -> dict[str, Any]:
    """List owner and registered members."""
    project = await require_project(session, project_id, user.id)
    owner = await session.get(User, project.owner_id)
    assert owner is not None
    rows = (
        await session.execute(
            select(ProjectMember, User)
            .join(User)
            .where(ProjectMember.project_id == project_id)
            .order_by(ProjectMember.joined_at, User.id)
        )
    ).all()
    return {
        "items": [member_out(owner, "OWNER")]
        + [member_out(u, m.role, m.joined_at) for m, u in rows]
    }


@router.post("/projects/{project_id}/members", status_code=201)
async def add_member(
    project_id: uuid.UUID, payload: MemberIn, session: Session, user: Actor
) -> dict[str, Any]:
    """Add existing active user by normalized email."""
    project = await require_project(session, project_id, user.id, "owner", lock=True)
    target = await session.scalar(
        select(User).where(func.lower(User.email) == payload.email.strip().lower(), User.is_active)
    )
    if target is None:
        raise ApiError(422, "USER_NOT_FOUND", "Пользователь не зарегистрирован или неактивен")
    if (
        target.id == project.owner_id
        or (await session.get(ProjectMember, (project_id, target.id))) is not None
    ):
        raise ApiError(409, "MEMBER_ALREADY_EXISTS", "Пользователь уже участник")
    member = ProjectMember(project_id=project_id, user_id=target.id, role=payload.role)
    session.add(member)
    audit(session, project_id, user.id, "member.added", target.id)
    await session.flush()
    return member_out(target, member.role, member.joined_at)


async def mutable_member(
    project_id: uuid.UUID, target_id: uuid.UUID, session: Session, user: Actor
) -> ProjectMember:
    """Serialize membership changes with project mutations."""
    project = await require_project(session, project_id, user.id, "owner", lock=True)
    if target_id == project.owner_id:
        raise ApiError(409, "OWNER_CHANGE_NOT_ALLOWED", "Владельца нельзя удалить или понизить")
    member = await session.get(ProjectMember, (project_id, target_id))
    if member is None:
        raise ApiError(404, "NOT_FOUND", "Участник не найден")
    return member


@router.patch("/projects/{project_id}/members/{target_id}")
async def change_role(
    project_id: uuid.UUID, target_id: uuid.UUID, payload: RoleIn, session: Session, user: Actor
) -> dict[str, Any]:
    """Change editor/viewer role under project lock."""
    member = await mutable_member(project_id, target_id, session, user)
    member.role = payload.role
    audit(session, project_id, user.id, "member.role_changed", target_id)
    await session.flush()
    target = await session.get(User, target_id)
    assert target is not None
    return member_out(target, member.role, member.joined_at)


@router.delete("/projects/{project_id}/members/{target_id}", status_code=204)
async def remove_member(
    project_id: uuid.UUID, target_id: uuid.UUID, session: Session, user: Actor
) -> Response:
    """Revoke membership on subsequent requests and SSE batches."""
    member = await mutable_member(project_id, target_id, session, user)
    await session.delete(member)
    audit(session, project_id, user.id, "member.removed", target_id)
    await session.flush()
    return Response(status_code=204)
