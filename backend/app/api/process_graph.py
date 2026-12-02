"""Bounded process visualization and verified counterexample mapping."""

import asyncio
import json
import uuid
from functools import lru_cache
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database.models import ModelVersion, PropertyResult, User, Verification
from app.db import get_session
from app.domain.behavioral_model import BehavioralModel
from app.domain.process_graph import GRAPH_VERSION, counterexample_graph, reachable_graph
from app.domain.verification import Counterexample
from app.errors import ApiError
from app.services.access import require_project

router = APIRouter(tags=["process-graph"])
Session = Annotated[AsyncSession, Depends(get_session)]
Actor = Annotated[User, Depends(get_current_user)]


@lru_cache(maxsize=128)
def cached_graph(
    document: str, graph_version: str, max_nodes: int, max_edges: int
) -> dict[str, Any]:
    """Cache by complete model document, evaluator version and limits, never by permissions."""
    if graph_version != GRAPH_VERSION:
        raise ValueError("Unsupported graph version")
    return reachable_graph(
        BehavioralModel.model_validate_json(document), max_nodes=max_nodes, max_edges=max_edges
    )


@router.get("/projects/{project_id}/models/{model_id}/process-graph")
async def get_graph(
    project_id: uuid.UUID,
    model_id: uuid.UUID,
    session: Session,
    user: Actor,
    max_nodes: Annotated[int, Query(ge=1, le=500)] = 200,
    max_edges: Annotated[int, Query(ge=1, le=1500)] = 500,
) -> dict[str, Any]:
    """Enumerate the selected model; truncated graphs do not imply any verification result."""
    await require_project(session, project_id, user.id)
    model = await session.get(ModelVersion, model_id)
    if model is None or model.project_id != project_id:
        raise ApiError(404, "NOT_FOUND", "Модель не найдена в этом проекте")
    graph = await asyncio.to_thread(
        cached_graph,
        json.dumps(model.document, sort_keys=True),
        GRAPH_VERSION,
        max_nodes,
        max_edges,
    )
    return {"model_version_id": str(model.id), **graph}


@router.get("/projects/{project_id}/verifications/{verification_id}/counterexample-graph")
async def get_trace_graph(
    project_id: uuid.UUID,
    verification_id: uuid.UUID,
    session: Session,
    user: Actor,
    property_result_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Use exact saved model and trace; a missing link never selects the latest model."""
    await require_project(session, project_id, user.id)
    run = await session.get(Verification, verification_id)
    if run is None or run.project_id != project_id:
        raise ApiError(404, "NOT_FOUND", "Прогон не найден в этом проекте")
    selected = None
    if property_result_id is not None:
        selected = await session.get(PropertyResult, property_result_id)
        if selected is None or selected.verification_id != verification_id:
            raise ApiError(404, "NOT_FOUND", "Результат свойства не найден в этом прогоне")
    else:
        candidates = list(
            await session.scalars(
                select(PropertyResult)
                .where(PropertyResult.verification_id == verification_id)
                .limit(2)
            )
        )
        if len(candidates) > 1:
            raise ApiError(
                422, "VALIDATION_ERROR", "Для нескольких свойств требуется property_result_id"
            )
        selected = candidates[0] if candidates else None
    model_id = selected.model_version_id if selected else run.model_version_id
    trace = selected.result.get("counterexample") if selected else run.counterexample
    identity = {
        "model_version_id": str(model_id) if model_id else None,
        "property_id": selected.property_id if selected else run.property_id,
    }
    if trace is None:
        return {**identity, "nodes": [], "edges": [], "trace_steps": []}
    model = await session.get(ModelVersion, model_id) if model_id else None
    if model is None or model.project_id != project_id:
        raise ApiError(409, "TRACE_MODEL_MISMATCH", "Связь трассы с моделью недоступна")
    try:
        graph = await asyncio.to_thread(
            counterexample_graph,
            BehavioralModel.model_validate(model.document),
            Counterexample.model_validate(trace),
        )
    except ValueError as error:
        raise ApiError(
            409, "TRACE_MODEL_MISMATCH", "Трасса не соответствует сохранённой модели"
        ) from error
    return {**identity, **graph}
