"""Authorized lifecycle of suggested requirement edits and isolated validations."""

import contextlib
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.analysis import (
    _assert_reasoning_supported,
    _resolve_reasoning,
    _verification_out,
)
from app.api.projects import _requirement_out
from app.auth import get_current_user
from app.database.models import FixProposal, User, Verification
from app.db import get_session
from app.errors import ApiError
from app.queue import enqueue_analysis, enqueue_proposal
from app.services import proposals
from app.services.access import audit, require_project
from app.services.idempotency import Operation

router = APIRouter(tags=["fix-proposals"])
Session = Annotated[AsyncSession, Depends(get_session)]
Actor = Annotated[User, Depends(get_current_user)]


class ProposalIn(BaseModel):
    property_result_id: uuid.UUID | None = None


class ValidationIn(BaseModel):
    reasoning: bool | None = None


class RevisionIn(BaseModel):
    candidate_text: str = Field(min_length=1, max_length=200_000)
    base_candidate_sha256: str = Field(pattern=r"^sha256:[a-f0-9]{64}$")


class AcceptIn(BaseModel):
    base_requirement_id: uuid.UUID


async def deliver_proposal(record: FixProposal) -> None:
    """A failed enqueue is recovered from the committed proposal by the worker sweep."""
    try:
        await enqueue_proposal(str(record.id), delivery_seq=record.delivery_seq)
    except Exception:
        return


@router.get("/projects/{project_id}/fix-proposals")
async def list_proposals(
    project_id: uuid.UUID,
    session: Session,
    user: Actor,
    source_verification_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Read generated edits within current project permissions."""
    await require_project(session, project_id, user.id)
    query = select(FixProposal).where(FixProposal.project_id == project_id)
    if source_verification_id:
        query = query.where(FixProposal.source_verification_id == source_verification_id)
    rows = await session.scalars(query.order_by(FixProposal.created_at.desc()).limit(100))
    return {"items": [await proposals.proposal_out(session, row) for row in rows]}


@router.get("/projects/{project_id}/fix-proposals/{proposal_id}")
async def get_proposal(
    project_id: uuid.UUID, proposal_id: uuid.UUID, session: Session, user: Actor
) -> dict[str, Any]:
    """Return the immutable draft and its latest validation decision."""
    await require_project(session, project_id, user.id)
    record = await proposals.proposal_in_project(session, project_id, proposal_id)
    return await proposals.proposal_out(session, record)


@router.post(
    "/projects/{project_id}/verifications/{verification_id}/fix-proposals",
    status_code=201,
    response_model=None,
)
async def create_proposal(
    project_id: uuid.UUID,
    verification_id: uuid.UUID,
    payload: ProposalIn,
    request: Request,
    session: Session,
    user: Actor,
) -> dict[str, Any] | Response:
    """Request or retry a draft without altering requirements or starting a validation."""
    await require_project(session, project_id, user.id, "write", lock=True)
    operation = Operation(request, project_id, user.id, payload.model_dump(mode="json"))
    if replay := await operation.replay(session):
        return replay
    run = await session.get(Verification, verification_id)
    if run is None or run.project_id != project_id:
        raise ApiError(404, "NOT_FOUND", "Прогон не найден в этом чате")
    record = await proposals.create_proposal(session, run, user.id, payload.property_result_id)
    data = await proposals.proposal_out(session, record)
    operation.save(session, data, 201)
    await session.commit()
    if record.status == "GENERATING":
        await deliver_proposal(record)
    return data


@router.post(
    "/projects/{project_id}/fix-proposals/{proposal_id}/revisions",
    status_code=201,
    response_model=None,
)
async def revise_proposal(
    project_id: uuid.UUID,
    proposal_id: uuid.UUID,
    payload: RevisionIn,
    request: Request,
    session: Session,
    user: Actor,
) -> dict[str, Any] | Response:
    """Persist an edited candidate separately, with no inherited validation result."""
    await require_project(session, project_id, user.id, "write", lock=True)
    operation = Operation(request, project_id, user.id, payload.model_dump(mode="json"))
    if replay := await operation.replay(session):
        return replay
    record = await proposals.proposal_in_project(session, project_id, proposal_id, lock=True)
    revision = await proposals.revise_proposal(
        session, record, user.id, payload.candidate_text, payload.base_candidate_sha256
    )
    data = await proposals.proposal_out(session, revision)
    operation.save(session, data, 201)
    await session.commit()
    return data


@router.post(
    "/projects/{project_id}/fix-proposals/{proposal_id}/validate",
    status_code=201,
    response_model=None,
)
async def validate_proposal(
    project_id: uuid.UUID,
    proposal_id: uuid.UUID,
    payload: ValidationIn,
    request: Request,
    session: Session,
    user: Actor,
) -> dict[str, Any] | Response:
    """Queue a separately labelled candidate run with the ordinary execution limits."""
    await require_project(session, project_id, user.id, "write", lock=True)
    operation = Operation(request, project_id, user.id, payload.model_dump(mode="json"))
    if replay := await operation.replay(session):
        return replay
    record = await proposals.proposal_in_project(session, project_id, proposal_id, lock=True)
    await proposals.reconcile_validation(session, record)
    if record.status == "VALIDATING" and record.validation_verification_id:
        existing = await session.get(Verification, record.validation_verification_id)
        assert existing is not None
        data = _verification_out(existing)
        operation.save(session, data, 201)
        await session.commit()
        return data
    capability = await _assert_reasoning_supported(payload.reasoning)
    info, sent = _resolve_reasoning(payload.reasoning, capability)
    run = await proposals.start_validation(session, record, user.id, payload.reasoning)
    run.reasoning_info = info
    assert run.run_config is not None and record.payload is not None
    snapshot = {
        **run.run_config,
        "llm": {
            **run.run_config["llm"],
            "send_reasoning": sent,
            "reasoning_provider_parameters": info["provider_parameters"],
            "reasoning_capability_state": info["capability_state"],
            "reasoning_effort": info["provider_parameters"].get("reasoning_effort"),
        },
    }
    run.run_config = snapshot
    run.input_key = proposals.validation_key(
        snapshot, record, record.payload["candidate_text"], payload.reasoning
    )
    data = _verification_out(run)
    operation.save(session, data, 201)
    await session.commit()
    with contextlib.suppress(Exception):
        await enqueue_analysis(str(run.id), reasoning=run.reasoning)
    return data


@router.post("/projects/{project_id}/fix-proposals/{proposal_id}/accept", response_model=None)
async def accept_proposal(
    project_id: uuid.UUID,
    proposal_id: uuid.UUID,
    payload: AcceptIn,
    request: Request,
    session: Session,
    user: Actor,
) -> dict[str, Any] | Response:
    """Explicit acceptance creates a new requirement revision with optimistic concurrency."""
    await require_project(session, project_id, user.id, "write", lock=True)
    operation = Operation(request, project_id, user.id, payload.model_dump(mode="json"))
    if replay := await operation.replay(session):
        return replay
    record = await proposals.proposal_in_project(session, project_id, proposal_id, lock=True)
    requirement = await proposals.accept_proposal(
        session, record, user.id, payload.base_requirement_id
    )
    data = (await _requirement_out(requirement, session)).model_dump(mode="json")
    operation.save(session, data, 200)
    await session.commit()
    return data


@router.post("/projects/{project_id}/fix-proposals/{proposal_id}/reject", response_model=None)
async def reject_proposal(
    project_id: uuid.UUID,
    proposal_id: uuid.UUID,
    request: Request,
    session: Session,
    user: Actor,
) -> dict[str, Any] | Response:
    """Reject an edit without changing the current requirement."""
    await require_project(session, project_id, user.id, "write", lock=True)
    operation = Operation(request, project_id, user.id, {})
    if replay := await operation.replay(session):
        return replay
    record = await proposals.proposal_in_project(session, project_id, proposal_id, lock=True)
    await proposals.reconcile_validation(session, record)
    if record.status in {"ACCEPTED", "VALIDATING"}:
        raise ApiError(409, "FIX_CONFLICT", "Предложение принято или ещё проверяется")
    if record.status != "REJECTED":
        record.status = "REJECTED"
        record.updated_at = datetime.now(UTC)
        record.lease_token = None
        record.lease_until = None
        audit(session, project_id, user.id, "fix.rejected", record.id)
    data = await proposals.proposal_out(session, record)
    operation.save(session, data, 200)
    await session.commit()
    return data
