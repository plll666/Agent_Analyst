"""Historical property reports bound to their exact model builds."""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database.models import (
    Artifact,
    LLMCallMetric,
    ModelAudit,
    ModelVersion,
    PropertyResult,
    User,
    Verification,
)
from app.db import get_session
from app.errors import ApiError
from app.services.access import require_project

router = APIRouter(tags=["property-results"])


@router.get("/projects/{project_id}/verifications/{verification_id}/audits")
async def audits(
    project_id: uuid.UUID,
    verification_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
) -> dict[str, Any]:
    """Return actual stored audits; an absent audit is never inferred as passed."""
    await require_project(session, project_id, user.id)
    run = await session.get(Verification, verification_id)
    if run is None or run.project_id != project_id:
        raise ApiError(404, "NOT_FOUND", "Прогон не найден в этом проекте")
    rows = await session.scalars(
        select(ModelAudit)
        .where(ModelAudit.verification_id == verification_id)
        .order_by(ModelAudit.build_index)
    )
    return {
        "items": [
            {
                **row.payload,
                "build_index": row.build_index,
                "model_version_id": str(row.model_version_id),
                "requirement_id": str(row.requirement_id),
            }
            for row in rows
        ]
    }


@router.get("/projects/{project_id}/verifications/{verification_id}/property-results")
async def property_results(
    project_id: uuid.UUID,
    verification_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
) -> dict[str, Any]:
    """An absent row means not checked, never an inferred PROPERTY_HOLDS."""
    await require_project(session, project_id, user.id)
    run = await session.get(Verification, verification_id)
    if run is None or run.project_id != project_id:
        raise ApiError(404, "NOT_FOUND", "Прогон не найден в этом проекте")
    rows = await session.scalars(
        select(PropertyResult)
        .where(PropertyResult.verification_id == verification_id)
        .order_by(PropertyResult.build_index, PropertyResult.property_id, PropertyResult.id)
    )
    ordered = []
    for row in rows:
        model = await session.get(ModelVersion, row.model_version_id)
        properties = model.document.get("properties", []) if model else []
        order = next(
            (index for index, prop in enumerate(properties) if prop.get("id") == row.property_id),
            len(properties),
        )
        ordered.append((row.build_index, order, row))
    items = []
    for _, _, row in sorted(ordered, key=lambda item: (item[0], item[1])):
        artifact_ids = list(
            await session.scalars(
                select(Artifact.id)
                .where(
                    Artifact.verification_id == verification_id,
                    Artifact.model_version_id == row.model_version_id,
                    Artifact.build_index == row.build_index,
                    Artifact.property_id == row.property_id,
                )
                .order_by(Artifact.kind, Artifact.id)
            )
        )
        result = dict(row.result)
        if result.get("error_detail"):
            result["error_detail"] = "Проверка свойства завершилась с ошибкой"
        items.append(
            {
                "id": str(row.id),
                "build_index": row.build_index,
                "model_version_id": str(row.model_version_id),
                "property_id": row.property_id,
                "description": row.description,
                "artifact_ids": [str(identifier) for identifier in artifact_ids],
                "result": result,
                "explanation": row.explanation,
            }
        )
    return {"items": items}


@router.get("/projects/{project_id}/verifications/{verification_id}/llm-metrics")
async def llm_metrics(
    project_id: uuid.UUID,
    verification_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
) -> dict[str, Any]:
    """Return safe real-call observations; absent usage stays null."""
    await require_project(session, project_id, user.id)
    run = await session.get(Verification, verification_id)
    if run is None or run.project_id != project_id:
        raise ApiError(404, "NOT_FOUND", "Прогон не найден в этом проекте")
    rows = await session.scalars(
        select(LLMCallMetric)
        .where(LLMCallMetric.verification_id == verification_id)
        .order_by(LLMCallMetric.started_at, LLMCallMetric.call_id)
    )
    return {"items": [row.payload for row in rows]}
