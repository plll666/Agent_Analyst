"""Persist fixes, bind their immutable source, and gate candidate acceptance."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.fix_proposals import FixProposalDraft, InvalidEditError, TextEdit, apply_text_edits
from app.agent.llm import LLMSettings
from app.agent.prompts import FIX_PROPOSAL_PROMPT_VERSION, INTENT_REVIEW_PROMPT_VERSION
from app.config import get_settings
from app.database.models import FixProposal, ModelVersion, PropertyResult, Requirement, Verification
from app.domain.behavioral_model import BehavioralModel, Property
from app.domain.input_key import compute_input_key
from app.domain.verification import VerificationExplanation, VerificationResult
from app.errors import ApiError
from app.repositories import projects, runs
from app.services.access import audit
from app.services.run_key import analysis_config_snapshot, analysis_input_key, bind_input


@dataclass(frozen=True)
class ProposalSource:
    requirement: Requirement
    model: BehavioralModel
    property: Property
    result: VerificationResult
    explanation: VerificationExplanation
    model_version_id: uuid.UUID
    property_result_id: uuid.UUID | None


async def source_for(
    session: AsyncSession, run: Verification, property_result_id: uuid.UUID | None = None
) -> ProposalSource:
    """Resolve only a saved violated property and its exact model and requirement."""
    if run.execution_status != "COMPLETED" or run.fix_proposal_id is not None:
        raise ApiError(422, "FIX_NOT_APPLICABLE", "Нужен завершённый исходный анализ")
    source = await session.get(Requirement, run.requirement_id) if run.requirement_id else None
    if source is None or source.project_id != run.project_id:
        raise ApiError(409, "FIX_SOURCE_UNAVAILABLE", "Исходная версия требования недоступна")
    saved = None
    if property_result_id:
        saved = await session.get(PropertyResult, property_result_id)
        if saved is None or saved.verification_id != run.id:
            raise ApiError(404, "NOT_FOUND", "Свойство не найдено в этом прогоне")
    else:
        saved = await session.scalar(
            select(PropertyResult).where(
                PropertyResult.verification_id == run.id,
                PropertyResult.model_version_id == run.model_version_id,
                PropertyResult.property_id == run.property_id,
            )
        )
    aggregate = runs.verification_to_domain(run)
    result = VerificationResult.model_validate(saved.result) if saved else aggregate.result
    explanation = (
        VerificationExplanation.model_validate(saved.explanation)
        if saved and saved.explanation
        else aggregate.explanation
    )
    if saved and saved.property_id != run.property_id and not saved.explanation:
        raise ApiError(422, "FIX_NOT_APPLICABLE", "Для свойства нет объяснения причины нарушения")
    if (
        result.status != "PROPERTY_VIOLATED"
        or result.counterexample is None
        or explanation.root_cause not in {"REQUIREMENT_ERROR", "MISSING_RULE"}
    ):
        raise ApiError(
            422, "FIX_NOT_APPLICABLE", "Предложения доступны для подтверждённых ошибок постановки"
        )
    mid = saved.model_version_id if saved else run.model_version_id
    model = await session.get(ModelVersion, mid) if mid else None
    if model is None or model.project_id != run.project_id or model.fix_proposal_id:
        raise ApiError(409, "FIX_SOURCE_UNAVAILABLE", "Модель исходного анализа недоступна")
    document = BehavioralModel.model_validate(model.document)
    prop = next((item for item in document.properties if item.id == result.property_id), None)
    if prop is None:
        raise ApiError(409, "FIX_SOURCE_UNAVAILABLE", "Исходное свойство не найдено в модели")
    return ProposalSource(
        source, document, prop, result, explanation, model.id, saved.id if saved else None
    )


async def create_proposal(
    session: AsyncSession,
    run: Verification,
    actor: uuid.UUID,
    property_result_id: uuid.UUID | None = None,
    *,
    retry_failed: bool = True,
) -> FixProposal:
    """Create once per immutable source property; retry only a failed generation."""
    source = await source_for(session, run, property_result_id)
    current = await projects.current_requirement(session, run.project_id)
    if current is None or current.id != source.requirement.id:
        raise ApiError(
            409, "FIX_SOURCE_STALE", "Постановка изменена. Запустите анализ текущей версии"
        )
    existing = await session.scalar(
        select(FixProposal)
        .where(
            FixProposal.parent_proposal_id.is_(None),
            FixProposal.source_verification_id == run.id,
            FixProposal.source_model_version_id == source.model_version_id,
            FixProposal.property_id == source.property.id,
        )
        .with_for_update()
    )
    if existing and (existing.status != "GENERATION_FAILED" or not retry_failed):
        return existing
    if not LLMSettings.from_env().is_configured:
        raise ApiError(503, "LLM_UNAVAILABLE", "Сервис предложений временно недоступен")
    active = await session.scalar(
        select(FixProposal.id)
        .where(
            FixProposal.project_id == run.project_id,
            FixProposal.status == "GENERATING",
        )
        .limit(1)
    )
    if active:
        raise ApiError(429, "ANALYSIS_LIMIT_REACHED", "В чате уже готовится предложение")
    now = datetime.now(UTC)
    record = existing or FixProposal(
        id=uuid.uuid4(),
        project_id=run.project_id,
        source_verification_id=run.id,
        source_requirement_id=source.requirement.id,
        source_model_version_id=source.model_version_id,
        source_property_result_id=source.property_result_id,
        property_id=source.property.id,
        created_by=actor,
        delivery_seq=0,
    )
    if existing:
        record.delivery_seq += 1
    record.status = "GENERATING"
    record.payload = None
    record.requested_by = actor
    record.updated_at = now
    record.lease_token = None
    record.lease_until = None
    record.deadline_at = now + timedelta(seconds=get_settings().analysis_deadline_seconds)
    record.generation_config = {
        "analysis": analysis_config_snapshot(run.reasoning),
        "fix_prompt": FIX_PROPOSAL_PROMPT_VERSION,
        "intent_prompt": INTENT_REVIEW_PROMPT_VERSION,
    }
    session.add(record)
    audit(session, run.project_id, actor, "fix.requested", record.id)
    await session.flush()
    return record


async def revise_proposal(
    session: AsyncSession,
    record: FixProposal,
    actor: uuid.UUID,
    candidate_text: str,
    base_candidate_sha256: str,
) -> FixProposal:
    """Create an unchecked child candidate without changing any previously checked text."""
    await reconcile_validation(session, record)
    if record.status not in {"READY", "VALIDATED"}:
        raise ApiError(409, "FIX_NOT_READY", "Редактировать можно готовое предложение")
    source = await projects.current_requirement(session, record.project_id)
    if source is None or source.id != record.source_requirement_id:
        raise ApiError(409, "FIX_SOURCE_STALE", "Исходная постановка уже изменена")
    previous = verified_candidate(record, source)
    if previous.candidate_sha256 != base_candidate_sha256:
        raise ApiError(409, "FIX_CANDIDATE_MISMATCH", "Редактируется другой кандидат")
    if not candidate_text.strip():
        raise ApiError(422, "VALIDATION_ERROR", "Текст кандидата не должен быть пустым")
    if len(candidate_text) > min(
        get_settings().import_max_text_chars, get_settings().llm_max_input_chars
    ):
        raise ApiError(422, "TEXT_TOO_LARGE", "Кандидат превышает допустимый размер текста")
    if candidate_text == previous.candidate_text:
        return record
    original = source.raw_text
    start = 0
    while (
        start < min(len(original), len(candidate_text)) and original[start] == candidate_text[start]
    ):
        start += 1
    suffix = 0
    while (
        suffix < min(len(original), len(candidate_text)) - start
        and original[len(original) - suffix - 1] == candidate_text[len(candidate_text) - suffix - 1]
    ):
        suffix += 1
    end = len(original) - suffix
    edits = (
        TextEdit(
            start=start,
            end=end,
            original_text=original[start:end],
            replacement_text=candidate_text[start : len(candidate_text) - suffix],
        ),
    )
    text, digest = apply_text_edits(original, edits)
    draft = FixProposalDraft(
        status="READY",
        edits=edits,
        candidate_text=text,
        candidate_sha256=digest,
        explanation=(
            "Пользователь изменил предложенный текст. "
            "Требуется новая проверка модели и смысла правила."
        ),
        assumptions=previous.assumptions,
    )
    now = datetime.now(UTC)
    revision = FixProposal(
        id=uuid.uuid4(),
        project_id=record.project_id,
        parent_proposal_id=record.id,
        source_verification_id=record.source_verification_id,
        source_requirement_id=record.source_requirement_id,
        source_model_version_id=record.source_model_version_id,
        source_property_result_id=record.source_property_result_id,
        property_id=record.property_id,
        status="READY",
        payload=draft.as_dict(),
        generation_config=record.generation_config,
        created_by=actor,
        requested_by=actor,
        deadline_at=now + timedelta(seconds=get_settings().analysis_deadline_seconds),
        created_at=now,
        updated_at=now,
        delivery_seq=0,
    )
    session.add(revision)
    await session.flush()
    audit(session, record.project_id, actor, "fix.revised", revision.id)
    return revision


async def proposal_in_project(
    session: AsyncSession, project_id: uuid.UUID, proposal_id: uuid.UUID, *, lock: bool = False
) -> FixProposal:
    """Scope identifiers to the authorized project before returning proposal contents."""
    query = select(FixProposal).where(
        FixProposal.id == proposal_id, FixProposal.project_id == project_id
    )
    if lock:
        query = query.with_for_update()
    record = await session.scalar(query.execution_options(populate_existing=True))
    if record is None:
        raise ApiError(404, "NOT_FOUND", "Предложение не найдено в этом чате")
    return record


async def reconcile_validation(session: AsyncSession, record: FixProposal) -> None:
    """Never leave a proposal validating after its run was cancelled, timed out or lost."""
    if record.status != "VALIDATING" or not record.validation_verification_id:
        return
    run = await session.get(Verification, record.validation_verification_id)
    if run and run.execution_status in {"COMPLETED", "FAILED", "CANCELLED"}:
        record.status = "VALIDATED"
        if record.validation_outcome is None:
            record.validation_outcome = {
                "can_accept": False,
                "verification_status": run.status,
                "intent_review": {
                    "status": "UNKNOWN",
                    "explanation": "Проверка кандидата не завершена полностью",
                },
            }
        record.updated_at = datetime.now(UTC)


def verified_candidate(record: FixProposal, source: Requirement) -> FixProposalDraft:
    """Reapply exact edits to the immutable source instead of trusting stored candidate text."""
    try:
        draft = FixProposalDraft.model_validate(record.payload)
        text, digest = apply_text_edits(source.raw_text, draft.edits)
    except (ValidationError, InvalidEditError) as error:
        raise ApiError(
            409, "FIX_CANDIDATE_MISMATCH", "Кандидат не соответствует исходному тексту"
        ) from error
    if text != draft.candidate_text or digest != draft.candidate_sha256 or draft.status != "READY":
        raise ApiError(409, "FIX_CANDIDATE_MISMATCH", "Кандидат не соответствует исходному тексту")
    if len(text) > min(get_settings().import_max_text_chars, get_settings().llm_max_input_chars):
        raise ApiError(422, "TEXT_TOO_LARGE", "Кандидат превышает допустимый размер текста")
    return draft


def validation_key(
    snapshot: dict[str, Any], record: FixProposal, text: str, reasoning: bool | None
) -> str:
    """Candidate checks cannot join or populate the ordinary analysis cache."""
    return compute_input_key(
        {
            "kind": "fix_validation",
            "proposal_id": str(record.id),
            "candidate_sha256": (record.payload or {}).get("candidate_sha256"),
            "fix_prompt": record.generation_config["fix_prompt"],
            "intent_prompt": INTENT_REVIEW_PROMPT_VERSION,
            "analysis": analysis_input_key(
                project_id=record.project_id,
                requirement_id=record.source_requirement_id,
                requirement_text=text,
                reasoning=reasoning,
                snapshot=snapshot,
            ),
        }
    )


async def start_validation(
    session: AsyncSession, record: FixProposal, actor: uuid.UUID, reasoning: bool | None
) -> Verification:
    """Queue a normal durable analysis whose input is the isolated candidate."""
    await reconcile_validation(session, record)
    if record.status == "VALIDATING" and record.validation_verification_id:
        run = await session.get(Verification, record.validation_verification_id)
        assert run is not None
        return run
    if record.status not in {"READY", "VALIDATED"}:
        raise ApiError(409, "FIX_NOT_READY", "Предложение ещё не готово к проверке")
    source = await session.get(Requirement, record.source_requirement_id)
    current = await projects.current_requirement(session, record.project_id)
    if source is None or current is None or source.id != current.id:
        raise ApiError(409, "FIX_SOURCE_STALE", "Исходная постановка уже изменена")
    draft = verified_candidate(record, source)
    snapshot = bind_input(analysis_config_snapshot(reasoning), record.project_id, source)
    from app.domain.input_key import text_digest

    snapshot["input"]["text_sha256"] = text_digest(draft.candidate_text or "")
    run = await runs.create_pending_verification(
        session,
        project_id=record.project_id,
        model_version_id=None,
        engine="TLC",
        requirement_id=source.id,
        created_by=actor,
        reasoning=reasoning,
        input_key=validation_key(snapshot, record, draft.candidate_text or "", reasoning),
        run_config=snapshot,
        parent_verification_id=record.source_verification_id,
    )
    run.fix_proposal_id = record.id
    record.validation_verification_id = run.id
    record.validation_outcome = None
    record.status = "VALIDATING"
    record.updated_at = datetime.now(UTC)
    audit(session, record.project_id, actor, "fix.validation_started", record.id)
    await session.flush()
    return run


async def accept_proposal(
    session: AsyncSession, record: FixProposal, actor: uuid.UUID, base_requirement_id: uuid.UUID
) -> Requirement:
    """Accept only a fully checked unchanged candidate, under the project lock."""
    if record.status == "ACCEPTED" and record.accepted_requirement_id:
        accepted = await session.get(Requirement, record.accepted_requirement_id)
        assert accepted is not None
        return accepted
    await reconcile_validation(session, record)
    outcome = record.validation_outcome or {}
    run = (
        await session.get(Verification, record.validation_verification_id)
        if record.validation_verification_id
        else None
    )
    if (
        record.status != "VALIDATED"
        or outcome.get("can_accept") is not True
        or outcome.get("intent_review", {}).get("status") != "PRESERVED"
        or run is None
        or run.execution_status != "COMPLETED"
        or run.status != "PROPERTY_HOLDS"
        or run.fix_proposal_id != record.id
    ):
        raise ApiError(
            409,
            "FIX_NOT_VERIFIED",
            "Для принятия нужна успешная проверка с сохранением смысла правила",
        )
    if base_requirement_id != record.source_requirement_id:
        raise ApiError(
            409, "FIX_SOURCE_STALE", "Базовая версия не совпадает с источником предложения"
        )
    source = await session.get(Requirement, record.source_requirement_id)
    if source is None:
        raise ApiError(409, "FIX_SOURCE_UNAVAILABLE", "Исходная постановка недоступна")
    draft = verified_candidate(record, source)
    if outcome.get("candidate_sha256") != draft.candidate_sha256:
        raise ApiError(409, "FIX_CANDIDATE_MISMATCH", "Проверен другой кандидат")
    accepted = await projects.add_requirement_version(
        session,
        record.project_id,
        raw_text=draft.candidate_text or "",
        base_requirement_id=base_requirement_id,
        origin="FIX_ACCEPTED",
        created_by=actor,
        source_import_id=source.source_import_id,
        source_modified=source.source_import_id is not None,
    )
    assert accepted is not None
    record.accepted_requirement_id = accepted.id
    record.status = "ACCEPTED"
    record.updated_at = datetime.now(UTC)
    audit(session, record.project_id, actor, "fix.accepted", record.id)
    return accepted


async def proposal_out(session: AsyncSession, record: FixProposal) -> dict[str, Any]:
    """Expose the draft and validation decision without delivery credentials or lease tokens."""
    await reconcile_validation(session, record)
    current = await projects.current_requirement(session, record.project_id)
    stale = current is None or current.id != record.source_requirement_id
    outcome = record.validation_outcome or {}
    return {
        "edits": [],
        "assumptions": [],
        "explanation": None,
        "candidate_text": None,
        "question": None,
        "behavioral_change": None,
        **(record.payload or {}),
        "id": str(record.id),
        "project_id": str(record.project_id),
        "parent_proposal_id": str(record.parent_proposal_id) if record.parent_proposal_id else None,
        "status": record.status,
        "source_verification_id": str(record.source_verification_id),
        "source_requirement_id": str(record.source_requirement_id),
        "source_model_version_id": str(record.source_model_version_id),
        "source_property_result_id": str(record.source_property_result_id)
        if record.source_property_result_id
        else None,
        "property_id": record.property_id,
        "validation_verification_id": str(record.validation_verification_id)
        if record.validation_verification_id
        else None,
        "accepted_requirement_id": str(record.accepted_requirement_id)
        if record.accepted_requirement_id
        else None,
        "intent_review": outcome.get("intent_review"),
        "is_stale": stale,
        "can_accept": record.status == "VALIDATED"
        and outcome.get("can_accept") is True
        and outcome.get("intent_review", {}).get("status") == "PRESERVED"
        and not stale,
        "created_at": record.created_at.isoformat(),
        "updated_at": record.updated_at.isoformat(),
    }
