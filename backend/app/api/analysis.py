import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, StringConstraints, ValidationError
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.capabilities import ReasoningCapability, detect_reasoning
from app.agent.errors import ReasoningUnsupportedError, public_llm_error
from app.agent.llm import (
    LLMConfigurationError,
    LLMError,
    LLMFactory,
    LLMResponseError,
    LLMSettings,
    client_from_env,
)
from app.agent.reasoning import (
    ReasoningCapabilityState,
    ReasoningConfirmation,
    ReasoningInfo,
    resolve_reasoning_plan,
)
from app.api.projects import _owned_project
from app.auth import get_current_user
from app.config import get_settings
from app.database.models import Artifact, ModelVersion, Requirement, User, VerificationEvent
from app.database.models import Verification as VerificationRecord
from app.db import get_session, session_scope
from app.domain.behavioral_model import BehavioralModel
from app.domain.verification import RootCause
from app.errors import LLM_UNAVAILABLE, NOT_FOUND, RUN_ALREADY_FINISHED, VALIDATION_ERROR, ApiError
from app.queue import enqueue_analysis, enqueue_check
from app.repositories import projects as projects_repo
from app.repositories import runs
from app.repositories.runs import verification_to_domain
from app.services import model_build
from app.services.access import audit, require_project
from app.services.diagnostics import (
    bind as diagnostic_bind,
)
from app.services.diagnostics import (
    event as diagnostic_event,
)
from app.services.diagnostics import (
    failure as diagnostic_failure,
)
from app.services.idempotency import Operation
from app.services.llm_capacity import CapacityLLMClient
from app.services.run_key import (
    analysis_config_snapshot,
    analysis_input_key,
    bind_input,
    llm_config_id,
    model_check_config_snapshot,
    model_check_input_key,
)
from app.services.storage import ObjectMissingError, StorageUnavailableError, verified_file

router = APIRouter(tags=["analysis"])

ENGINE_WHEN_RUN = "TLC"


class ModelBuildIn(BaseModel):
    requirement_id: uuid.UUID | None = None


class AnalysisStartIn(BaseModel):
    requirement_id: uuid.UUID | None = None
    reasoning: bool | None = None
    force_recompute: bool = False


class AnalysisAnswerIn(BaseModel):
    base_requirement_id: uuid.UUID
    answer: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ModelVersionOut(BaseModel):
    fix_proposal_id: str | None = None
    id: str
    project_id: str
    version: int
    source: str
    requirement_id: str | None = None
    parent_version_id: str | None = None
    schema_hash: str
    validation_status: str
    validation_errors: list[str]
    document: dict[str, Any]
    created_at: str


def _model_out(record: ModelVersion) -> ModelVersionOut:
    return ModelVersionOut(
        id=str(record.id),
        fix_proposal_id=str(record.fix_proposal_id) if record.fix_proposal_id else None,
        project_id=str(record.project_id),
        version=record.version,
        source=record.source,
        requirement_id=str(record.requirement_id) if record.requirement_id else None,
        parent_version_id=str(record.parent_version_id) if record.parent_version_id else None,
        schema_hash=record.schema_hash,
        validation_status=record.validation_status,
        validation_errors=list(record.validation_errors or []),
        document=record.document,
        created_at=record.created_at.isoformat(),
    )


def _verification_out(record: VerificationRecord) -> dict[str, Any]:
    """Плоский ресурс прогона: домен уже свёрнут, остаётся идентичность записи."""
    payload = verification_to_domain(record).model_dump(mode="json")
    payload.update(
        {
            "id": str(record.id),
            "fix_proposal_id": str(record.fix_proposal_id) if record.fix_proposal_id else None,
            "input_kind": "FIX_CANDIDATE" if record.fix_proposal_id else "REQUIREMENT",
            "project_id": str(record.project_id),
            "model_version_id": (str(record.model_version_id) if record.model_version_id else None),
            "requirement_id": (str(record.requirement_id) if record.requirement_id else None),
            "reasoning": record.reasoning,
            "reasoning_info": record.reasoning_info,
            "request_id": str(record.request_id) if record.request_id else None,
            "created_by": {"id": str(record.created_by), "display_name": None}
            if record.created_by
            else None,
            "cancel_requested_by": {"id": str(record.cancel_requested_by), "display_name": None}
            if record.cancel_requested_by
            else None,
            "parent_verification_id": str(record.parent_verification_id)
            if record.parent_verification_id
            else None,
            "freshness": {
                "requirement": "UNKNOWN",
                "configuration": "UNKNOWN",
                "current_requirement_id": None,
            },
            "report_capabilities": {
                "property_results": True,
                "coverage_audit": True,
                "llm_metrics": True,
            },
            "created_at": record.created_at.isoformat(),
            "execution_status": record.execution_status,
            "input_key": record.input_key,
            "reason_code": record.reason_code,
            "run_config": record.run_config,
            "started_at": record.started_at.isoformat() if record.started_at else None,
            "finished_at": record.finished_at.isoformat() if record.finished_at else None,
            "deadline_at": record.deadline_at.isoformat() if record.deadline_at else None,
            "last_event_seq": record.last_event_seq,
            "active_stages": [],
        }
    )
    return payload


async def _active_stages(session: AsyncSession, record: VerificationRecord) -> list[dict[str, Any]]:
    if record.execution_status in {"COMPLETED", "FAILED", "CANCELLED"}:
        return []
    events = list(
        await session.scalars(
            select(VerificationEvent)
            .where(
                VerificationEvent.verification_id == record.id,
                VerificationEvent.stage_id.is_not(None),
            )
            .order_by(VerificationEvent.seq.desc())
        )
    )
    latest: dict[str, dict[str, Any]] = {}
    for event in events:
        if event.stage_id is not None and event.stage_id not in latest and "stage" in event.data:
            latest[event.stage_id] = event.data["stage"]
    return [stage for stage in latest.values() if stage.get("state") == "RUNNING"]


@router.get("/projects/{project_id}/models")
async def list_models(
    project_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    before: Annotated[int | None, Query(ge=1)] = None,
) -> dict[str, Any]:
    """Версии модели проекта по убыванию."""
    await _owned_project(session, project_id, user)
    listed = await runs.list_models_for_owner(
        session, project_id, user.id, limit=limit + 1, before=before
    )
    return {
        "items": [_model_out(item) for item in listed[:limit]],
        "next_cursor": str(listed[limit - 1].version) if len(listed) > limit else None,
    }


@router.get("/projects/{project_id}/verifications")
async def list_verifications(
    project_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    before: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Прогоны проекта, новые сверху."""
    await _owned_project(session, project_id, user)
    listed = await runs.list_verifications(
        session, project_id, user.id, limit=limit + 1, before=before
    )
    items = []
    for record in listed[:limit]:
        item = await _verification_resource(record, session)
        item["active_stages"] = await _active_stages(session, record)
        items.append(item)
    return {
        "items": items,
        "next_cursor": str(listed[limit - 1].id) if len(listed) > limit else None,
    }


@router.get("/projects/{project_id}/models/{model_id}", response_model=ModelVersionOut)
async def get_model(
    project_id: uuid.UUID,
    model_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
) -> ModelVersionOut:
    """Read an older model without fetching every preceding history page."""
    await _owned_project(session, project_id, user)
    model = await session.get(ModelVersion, model_id)
    if model is None or model.project_id != project_id:
        raise ApiError(404, NOT_FOUND, "Модель не найдена в этом чате")
    return _model_out(model)


async def _owned_run(
    session: AsyncSession, project_id: uuid.UUID, verification_id: uuid.UUID, user: User
) -> VerificationRecord:
    await _owned_project(session, project_id, user)
    record = await runs.get_verification_for_owner(session, verification_id, user.id)
    if record is None or record.project_id != project_id:
        raise ApiError(404, NOT_FOUND, "Прогон не найден в этом проекте")
    return record


@router.get("/projects/{project_id}/verifications/{verification_id}")
async def get_verification(
    project_id: uuid.UUID,
    verification_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
) -> dict[str, Any]:
    """Получить полный ресурс прогона владельца проекта."""
    record = await _owned_run(session, project_id, verification_id, user)
    item = await _verification_resource(record, session)
    item["active_stages"] = await _active_stages(session, record)
    return item


@router.get("/projects/{project_id}/verifications/{verification_id}/events")
async def list_events(
    project_id: uuid.UUID,
    verification_id: uuid.UUID,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
    after_seq: int = 0,
    limit: int = 100,
) -> dict[str, Any]:
    """Вернуть сохранённые события после курсора."""
    await _owned_run(session, project_id, verification_id, user)
    if after_seq < 0 or not 1 <= limit <= 500:
        raise ApiError(422, VALIDATION_ERROR, "Неверный курсор или размер страницы")
    rows = list(
        await session.scalars(
            select(VerificationEvent)
            .where(
                VerificationEvent.verification_id == verification_id,
                VerificationEvent.seq > after_seq,
            )
            .order_by(VerificationEvent.seq)
            .limit(limit + 1)
        )
    )
    items = [
        {
            "schema_version": 1,
            "verification_id": str(verification_id),
            "seq": row.seq,
            "occurred_at": row.occurred_at.isoformat(),
            "type": row.type,
            "data": row.data,
        }
        for row in rows[:limit]
    ]
    return {
        "items": items,
        "next_after_seq": items[-1]["seq"] if items else after_seq,
        "has_more": len(rows) > limit,
    }


@router.get("/projects/{project_id}/verifications/{verification_id}/events/stream")
async def stream_events(
    project_id: uuid.UUID,
    verification_id: uuid.UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
    after_seq: int = 0,
) -> StreamingResponse:
    """Передавать события SSE с возможностью продолжения после курсора."""
    await _owned_run(session, project_id, verification_id, user)
    last_id = request.headers.get("last-event-id")
    try:
        cursor = int(last_id) if last_id is not None else after_seq
    except ValueError as error:
        raise ApiError(422, VALIDATION_ERROR, "Неверный курсор событий") from error
    if cursor < 0:
        raise ApiError(422, VALIDATION_ERROR, "Неверный курсор событий")
    await session.commit()

    async def events() -> AsyncIterator[str]:
        current = cursor
        last_heartbeat = asyncio.get_running_loop().time()
        while not await request.is_disconnected():
            async with session_scope() as event_session:
                try:
                    await get_current_user(event_session, request.cookies.get("session"))
                    await require_project(event_session, project_id, user.id)
                except ApiError:
                    return
                rows = list(
                    await event_session.scalars(
                        select(VerificationEvent)
                        .where(
                            VerificationEvent.verification_id == verification_id,
                            VerificationEvent.seq > current,
                        )
                        .order_by(VerificationEvent.seq)
                        .limit(500)
                    )
                )
                run_state = await event_session.scalar(
                    select(VerificationRecord.execution_status).where(
                        VerificationRecord.id == verification_id
                    )
                )
            for row in rows:
                current = row.seq
                envelope = {
                    "schema_version": 1,
                    "verification_id": str(verification_id),
                    "seq": row.seq,
                    "occurred_at": row.occurred_at.isoformat(),
                    "type": row.type,
                    "data": row.data,
                }
                data = json.dumps(envelope, ensure_ascii=False)
                yield f"id: {row.seq}\nevent: {row.type}\ndata: {data}\n\n"
            if run_state in {"COMPLETED", "FAILED", "CANCELLED"} and len(rows) < 500:
                break
            now = asyncio.get_running_loop().time()
            if now - last_heartbeat >= 15:
                yield ": heartbeat\n\n"
                last_heartbeat = now
            await asyncio.sleep(0.5)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/projects/{project_id}/analyses/{verification_id}/cancel")
async def cancel_analysis(
    project_id: uuid.UUID,
    verification_id: uuid.UUID,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
) -> dict[str, Any]:
    """Запросить отмену прогона, сохранив атомарный переход состояния."""
    await require_project(session, project_id, user.id, "write", lock=True)
    await _owned_run(session, project_id, verification_id, user)
    record = await session.scalar(
        select(VerificationRecord).where(VerificationRecord.id == verification_id).with_for_update()
    )
    assert record is not None
    if record.execution_status in {"COMPLETED", "FAILED"}:
        raise ApiError(409, RUN_ALREADY_FINISHED, "Прогон уже завершён")
    if record.execution_status == "CANCELLED":
        return _verification_out(record)
    record.cancel_requested_by = user.id
    if record.execution_status == "QUEUED":
        record.execution_status = "CANCELLED"
        record.status = "CANCELLED"
        record.business_summary = "Анализ отменён пользователем"
        record.finished_at = datetime.now(UTC)
        event_type = "run.finished"
    else:
        record.execution_status = "CANCELLING"
        response.status_code = 202
        event_type = "run.updated"
    record.last_event_seq += 1
    session.add(
        VerificationEvent(
            id=uuid.uuid4(),
            verification_id=record.id,
            seq=record.last_event_seq,
            type=event_type,
            stage_id=None,
            data={"execution_status": record.execution_status, "status": record.status},
            occurred_at=datetime.now(UTC),
        )
    )
    audit(session, project_id, user.id, "analysis.cancel_requested", record.id)
    await session.flush()
    return _verification_out(record)


@router.post(
    "/projects/{project_id}/verifications",
    response_model=None,
    status_code=status.HTTP_201_CREATED,
)
async def start_verification(
    project_id: uuid.UUID,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
) -> dict[str, Any] | Response:
    """Создать прогон в статусе ``PENDING`` и поставить его в очередь.

    Проверку выполняет воркер, а не этот запрос. Очередь пополняется после коммита,
    иначе воркер заберёт задачу раньше, чем строка станет видна другим транзакциям.
    """
    await require_project(session, project_id, user.id, "write", lock=True)
    operation = Operation(request, project_id, user.id, {})
    if replay := await operation.replay(session):
        return replay
    latest = await runs.latest_model_version(session, project_id, user.id)
    if latest is None:
        raise ApiError(422, VALIDATION_ERROR, "Модель ещё не построена — проверять нечего")
    if latest.validation_status != "VALID":
        problems = "; ".join(latest.validation_errors or []) or "причина не указана"
        raise ApiError(422, VALIDATION_ERROR, f"Модель не прошла валидацию: {problems}")

    try:
        BehavioralModel.model_validate(latest.document)
    except ValidationError as error:
        raise ApiError(422, VALIDATION_ERROR, f"Модель не прошла валидацию: {error}") from error

    snapshot = model_check_config_snapshot()
    pending = await runs.create_pending_verification(
        session,
        project_id=project_id,
        created_by=user.id,
        model_version_id=latest.id,
        engine=ENGINE_WHEN_RUN,
        input_key=model_check_input_key(
            project_id=project_id, model_version_id=latest.id, snapshot=snapshot
        ),
        run_config=snapshot,
        requirement_id=latest.requirement_id,
    )
    audit(session, project_id, user.id, "analysis.started", pending.id)
    result = _verification_out(pending)
    operation.save(session, result, 201)
    await session.commit()
    await _deliver_after_commit(enqueue_check, str(pending.id))
    return result


def get_llm_factory() -> LLMFactory:
    """Вернуть фабрику клиента LLM.

    Зависимость отдаёт функцию, а не клиента: права на проект проверяются до
    создания соединения с провайдером, и чужой проект не должен упираться в 503
    из-за ненастроенной LLM.
    """
    return client_from_env


async def _resolve_requirement(
    session: AsyncSession,
    project_id: uuid.UUID,
    requirement_id: uuid.UUID | None,
    user: User,
) -> Requirement | None:
    """Выбрать версию требования: указанную или текущую.

    Raises:
        ApiError: указанная версия не найдена в этом проекте.
    """
    if requirement_id is None:
        return await projects_repo.current_requirement(session, project_id)
    found = await projects_repo.get_requirement_for_owner(session, requirement_id, user.id)
    if found is None or found.project_id != project_id:
        raise ApiError(404, NOT_FOUND, "Требование не найдено в этом проекте")
    return found


@router.post(
    "/projects/{project_id}/analyses", status_code=status.HTTP_201_CREATED, response_model=None
)
async def start_analysis(
    project_id: uuid.UUID,
    request: Request,
    payload: AnalysisStartIn,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
) -> dict[str, Any] | Response:
    """Запустить итерацию агента.

    Агент строит модель по тексту требования, проверяет её детерминированным
    движком и объясняет результат. Всё это происходит в фоне: запрос отвечает
    сразу прогоном в статусе ``PENDING``, а результат появляется позже.
    """
    await require_project(session, project_id, user.id, "write", lock=True)
    operation = Operation(request, project_id, user.id, payload.model_dump(mode="json"))
    if replay := await operation.replay(session):
        return replay
    requirement = await _resolve_requirement(session, project_id, payload.requirement_id, user)
    if requirement is None:
        raise ApiError(
            422, VALIDATION_ERROR, "Сначала сохраните текст требования: анализировать нечего"
        )
    if len(requirement.raw_text) > get_settings().llm_max_input_chars:
        raise ApiError(422, VALIDATION_ERROR, "Текст превышает лимит входа настроенной LLM")
    _assert_llm_configured()

    capability = await _assert_reasoning_supported(payload.reasoning)
    info, sent_reasoning = _resolve_reasoning(payload.reasoning, capability)
    snapshot = bind_input(analysis_config_snapshot(payload.reasoning), project_id, requirement)
    snapshot["llm"]["reasoning_provider_parameters"] = info["provider_parameters"]
    snapshot["llm"]["reasoning_capability_state"] = info["capability_state"]
    snapshot["llm"]["send_reasoning"] = sent_reasoning
    snapshot["llm"]["reasoning_effort"] = info["provider_parameters"].get("reasoning_effort")
    input_key = analysis_input_key(
        project_id=project_id,
        requirement_id=requirement.id,
        requirement_text=requirement.raw_text,
        reasoning=payload.reasoning,
        snapshot=snapshot,
    )
    if not payload.force_recompute:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": input_key}
        )
        prior = await session.scalars(
            select(VerificationRecord)
            .where(
                VerificationRecord.project_id == project_id,
                VerificationRecord.input_key == input_key,
            )
            .order_by(VerificationRecord.created_at.desc())
        )
        matching = list(prior)
        reusable = None
        for candidate in matching:
            if (
                candidate.execution_status == "COMPLETED"
                and candidate.status in {"PROPERTY_HOLDS", "PROPERTY_VIOLATED"}
                and candidate.root_cause != "AGENT_ERROR"
                and await _artifacts_present(session, candidate)
            ):
                reusable = candidate
                break
        active = next(
            (row for row in matching if row.execution_status in {"QUEUED", "RUNNING"}),
            None,
        )
        if active is None and any(row.execution_status == "CANCELLING" for row in matching):
            raise ApiError(409, "RUN_CANCELLING", "Совпадающий прогон отменяется")
        selected = active or reusable
        if selected is not None:
            response.status_code = 200
            mode = "IN_PROGRESS" if active is not None else "REUSED"
            result = _verification_out(selected)
            result["submission"] = {
                "mode": mode,
                "input_key": input_key,
                "matched_verification_id": str(selected.id),
            }
            operation.save(session, result, 200)
            await session.commit()
            return result
    pending = await runs.create_pending_verification(
        session,
        project_id=project_id,
        created_by=user.id,
        model_version_id=None,
        engine=ENGINE_WHEN_RUN,
        # Требование фиксируется при запуске: воркер обязан проверить именно
        # выбранный текст, а не тот, что станет «текущим», пока задача ждёт.
        requirement_id=requirement.id,
        reasoning=payload.reasoning,
        reasoning_info=info,
        input_key=input_key,
        run_config=snapshot,
    )
    audit(session, project_id, user.id, "analysis.started", pending.id)
    result = _verification_out(pending)
    result["submission"] = {
        "mode": "CREATED",
        "input_key": input_key,
        "matched_verification_id": None,
    }
    operation.save(session, result, 201)
    await session.commit()
    await _deliver_after_commit(enqueue_analysis, str(pending.id), reasoning=payload.reasoning)
    return result


@router.post(
    "/projects/{project_id}/analyses/{verification_id}/answer",
    response_model=None,
    status_code=status.HTTP_201_CREATED,
)
async def answer_analysis(
    project_id: uuid.UUID,
    request: Request,
    verification_id: uuid.UUID,
    payload: AnalysisAnswerIn,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
) -> dict[str, Any] | Response:
    """Ответить на вопрос агента и начать следующую итерацию.

    Ответ не правит модель: он дополняет текст требования, и агент строит по
    нему новую версию модели. Прежние версии требования и модели остаются
    на месте — из них и складывается цепочка итераций.
    """
    await require_project(session, project_id, user.id, "write", lock=True)
    operation = Operation(request, project_id, user.id, payload.model_dump(mode="json"))
    if replay := await operation.replay(session):
        return replay
    record = await runs.get_verification_for_owner(session, verification_id, user.id)
    if record is None or record.project_id != project_id:
        raise ApiError(404, NOT_FOUND, "Прогон не найден в этом проекте")
    if record.fix_proposal_id:
        raise ApiError(422, "FIX_CANDIDATE_RUN", "Примите правку или уточните исходную постановку")
    if not record.question:
        raise ApiError(422, VALIDATION_ERROR, "У этого прогона нет вопроса: отвечать не на что")
    if record.root_cause == RootCause.AGENT_ERROR:
        raise ApiError(
            422,
            VALIDATION_ERROR,
            "Объяснение признало ошибку модели: это не вопрос к требованию, отвечать не на что",
        )
    original = (
        await session.get(Requirement, record.requirement_id) if record.requirement_id else None
    )
    if original is None or original.project_id != project_id:
        raise ApiError(422, VALIDATION_ERROR, "Исходная версия требования недоступна")
    if payload.base_requirement_id != original.id:
        raise ApiError(
            409, "REQUIREMENT_VERSION_CONFLICT", "Базовая версия не совпадает с исходным прогоном"
        )
    clarified_text = f"{original.raw_text}\n\nУточнение пользователя: {payload.answer}"
    if len(clarified_text) > get_settings().llm_max_input_chars:
        raise ApiError(422, VALIDATION_ERROR, "Текст превышает лимит входа настроенной LLM")
    _assert_llm_configured()
    capability = await _assert_reasoning_supported(record.reasoning)
    info, sent_reasoning = _resolve_reasoning(record.reasoning, capability)

    clarified = await projects_repo.add_requirement_version(
        session,
        project_id,
        raw_text=clarified_text,
        base_requirement_id=payload.base_requirement_id,
        origin="CLARIFICATION",
        created_by=user.id,
        source_import_id=original.source_import_id,
        source_modified=original.source_import_id is not None,
    )
    if clarified is None:
        raise ApiError(404, NOT_FOUND, "Проект не найден")
    snapshot = bind_input(analysis_config_snapshot(record.reasoning), project_id, clarified)
    snapshot["llm"]["reasoning_provider_parameters"] = info["provider_parameters"]
    snapshot["llm"]["reasoning_capability_state"] = info["capability_state"]
    snapshot["llm"]["send_reasoning"] = sent_reasoning
    snapshot["llm"]["reasoning_effort"] = info["provider_parameters"].get("reasoning_effort")
    pending = await runs.create_pending_verification(
        session,
        project_id=project_id,
        parent_verification_id=record.id,
        created_by=user.id,
        model_version_id=None,
        engine=ENGINE_WHEN_RUN,
        # Прогон ссылается на уточнённый текст, а не на предыдущий.
        requirement_id=clarified.id,
        reasoning=record.reasoning,
        reasoning_info=info,
        input_key=analysis_input_key(
            project_id=project_id,
            requirement_id=clarified.id,
            requirement_text=clarified.raw_text,
            reasoning=record.reasoning,
            snapshot=snapshot,
        ),
        run_config=snapshot,
    )
    audit(session, project_id, user.id, "analysis.answered", pending.id)
    result = _verification_out(pending)
    operation.save(session, result, 201)
    await session.commit()
    await _deliver_after_commit(enqueue_analysis, str(pending.id), reasoning=record.reasoning)
    return result


async def _assert_reasoning_supported(reasoning: bool | None) -> ReasoningCapability:
    """Resolve capability without treating a probe as confirmation of the actual run."""
    capability = await detect_reasoning(LLMSettings.from_env())
    if (capability.available is False and reasoning is True) or (
        capability.always_on and reasoning is False
    ):
        raise ApiError(
            422, "REASONING_UNSUPPORTED", "Выбранный режим рассуждений не поддерживается"
        )
    return capability


def _resolve_reasoning(
    requested: bool | None, capability: ReasoningCapability
) -> tuple[dict[str, Any], bool | None]:
    """Apply server default policy; unknown modes keep provider defaults only for null selection."""
    settings = LLMSettings.from_env()
    try:
        plan = resolve_reasoning_plan(
            requested=requested,
            capability_state=capability.state or ReasoningCapabilityState.UNKNOWN,
            reasoning_effort=settings.reasoning_effort,
            adapter_name=settings.reasoning_adapter,
        )
    except ReasoningUnsupportedError as error:
        raise ApiError(422, "REASONING_UNSUPPORTED", public_llm_error(error)) from error
    info = ReasoningInfo(
        requested=requested,
        effective_mode=plan.effective_mode,
        capability_state=plan.capability_state,
        confirmation=ReasoningConfirmation.UNKNOWN,
        provider_parameters=plan.provider_parameters,
    )
    sent = None if not plan.provider_parameters else plan.effective_mode.value == "ON"
    return info.as_dict(), sent


@router.get("/llm/capabilities")
async def llm_capabilities(
    _: Annotated[User, Depends(get_current_user)],
) -> dict[str, Any]:
    """Что умеет настроенная модель: сейчас — только режим рассуждений.

    Фронт спрашивает это перед показом галочки, поэтому ответ кешируется в
    процессе и не ходит к провайдеру на каждое открытие страницы.
    """
    settings = LLMSettings.from_env()
    capability = await detect_reasoning(settings)
    return {
        "config_id": llm_config_id(settings),
        "model": settings.model,
        "reasoning": capability.as_dict(),
        "output_token_limit": {
            "configured": settings.max_output_tokens is not None,
            "parameter": settings.token_limit_parameter,
            "max_tokens": settings.max_output_tokens,
            "provider_confirmation": "UNKNOWN",
        },
        "monetary_hard_cap": False,
    }


def _assert_llm_configured() -> None:
    """Проверить, что провайдер настроен, до постановки задачи в очередь."""
    settings = LLMSettings.from_env()
    if not settings.is_configured:
        raise ApiError(
            503,
            LLM_UNAVAILABLE,
            "LLM не настроена: не заданы " + ", ".join(settings.missing()),
        )


@router.post(
    "/projects/{project_id}/models",
    status_code=status.HTTP_201_CREATED,
    response_model=ModelVersionOut,
)
async def build_model(
    project_id: uuid.UUID,
    payload: ModelBuildIn,
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
    user: Annotated[User, Depends(get_current_user)],
    llm_factory: Annotated[LLMFactory, Depends(get_llm_factory)],
) -> ModelVersionOut | Response:
    """Построить модель по сохранённому тексту требования.

    Модель строит агент, а не этот запрос: здесь проверка прав, выбор версии
    требования и запись результата. Текст требования читается и фиксируется до
    вызова LLM, чтобы не держать транзакцию на время сетевого запроса. Проверка
    модели запускается отдельно через ``POST /projects/{id}/verifications``.
    """
    await require_project(session, project_id, user.id, "write", lock=True)
    requirement = await _resolve_requirement(session, project_id, payload.requirement_id, user)
    if requirement is None:
        raise ApiError(
            422,
            VALIDATION_ERROR,
            "Сначала сохраните текст требования: строить модель не из чего",
        )
    await session.commit()

    operation = Operation(request, project_id, user.id, payload.model_dump(mode="json"))
    async with operation.execution_lock(session, get_settings().analysis_deadline_seconds):
        await require_project(session, project_id, user.id, "write", lock=True)
        if replay := await operation.replay(session):
            await session.commit()
            return replay
        await session.commit()

        async def authorize() -> None:
            await require_project(session, project_id, user.id, "write", lock=True)

        settings = LLMSettings.from_env()
        try:
            original_client = llm_factory()
            client = CapacityLLMClient(
                original_client,
                async_sessionmaker(bind=session.bind, expire_on_commit=False),
                datetime.now(UTC) + timedelta(seconds=get_settings().analysis_deadline_seconds),
            )
        except LLMConfigurationError as error:
            raise ApiError(503, LLM_UNAVAILABLE, public_llm_error(error)) from error
        try:
            record = await model_build.build_model_version(
                session,
                project_id=project_id,
                requirement=requirement,
                client=client,
                attempts=settings.max_attempts,
                created_by=user.id,
                before_save=authorize,
            )
        except model_build.ProjectNotFoundError as error:
            raise ApiError(404, NOT_FOUND, str(error)) from error
        except LLMResponseError as error:
            raise ApiError(
                422, VALIDATION_ERROR, f"Агент не смог построить модель: {public_llm_error(error)}"
            ) from error
        except LLMError as error:
            raise ApiError(503, LLM_UNAVAILABLE, public_llm_error(error)) from error
        finally:
            await client.aclose()
        result = _model_out(record)
        operation.save(session, result.model_dump(mode="json"), 201)
        await session.commit()
        return result


async def _deliver_after_commit(
    enqueue: Callable[..., Awaitable[None]], verification_id: str, **kwargs: Any
) -> None:
    """Redis failure leaves a valid QUEUED resource and durable delivery intention."""
    import logging

    diagnostic_bind(verification_id=verification_id, job_id=verification_id)
    try:
        await enqueue(verification_id, **kwargs)
    except Exception as error:
        diagnostic_failure("queue.delivery_deferred", error)
        logging.getLogger(__name__).warning(
            "Delivery deferred for verification %s", verification_id
        )

    else:
        diagnostic_event("queue.delivery_confirmed", dependency="redis")


async def _verification_resource(
    record: VerificationRecord, session: AsyncSession
) -> dict[str, Any]:
    """Compute text freshness independently of configuration compatibility."""
    payload = _verification_out(record)
    current = await projects_repo.current_requirement(session, record.project_id)
    config = record.run_config
    configuration = "UNKNOWN"
    if config and config.get("schema_version") == 2:
        saved = {key: value for key, value in config.items() if key != "input"}
        current_config = (
            model_check_config_snapshot()
            if saved.get("kind") == "model_check"
            else analysis_config_snapshot(record.reasoning)
        )
        # GET does not probe the provider or reconstruct historical reasoning evidence.
        if saved.get("kind") == "analysis" and saved.get("llm", {}).get(
            "config_id"
        ) == current_config.get("llm", {}).get("config_id"):
            for field in (
                "send_reasoning",
                "reasoning_effort",
                "reasoning_provider_parameters",
                "reasoning_capability_state",
            ):
                current_config["llm"][field] = saved["llm"].get(field)
        configuration = "MATCH" if saved == current_config else "DIFFERENT"
    payload["freshness"] = {
        "requirement": "UNKNOWN"
        if not current or not record.requirement_id
        else "CURRENT"
        if current.id == record.requirement_id
        else "PREVIOUS",
        "configuration": configuration,
        "current_requirement_id": str(current.id) if current else None,
    }
    for field in ("created_by", "cancel_requested_by"):
        identifier = getattr(record, field)
        author = await session.get(User, identifier) if identifier else None
        payload[field] = (
            {"id": str(author.id), "display_name": author.display_name} if author else None
        )
    return payload


async def _artifacts_present(session: AsyncSession, run: VerificationRecord) -> bool:
    """A historical success is reusable only while its required files are verifiable."""
    if run.model_version_id is None:
        return False
    rows = list(
        await session.scalars(
            select(Artifact).where(
                Artifact.verification_id == run.id,
                Artifact.model_version_id == run.model_version_id,
            )
        )
    )
    bundles: dict[tuple[int | None, str], set[str]] = {}
    for artifact in rows:
        if artifact.property_id is None:
            continue
        bundles.setdefault((artifact.build_index, artifact.property_id), set()).add(artifact.kind)
    if not bundles or any(
        not {"tla_spec", "tlc_config", "tlc_output"}.issubset(kinds) for kinds in bundles.values()
    ):
        return False
    try:
        for artifact in rows:
            spool = await asyncio.to_thread(
                verified_file, artifact.storage_uri, artifact.sha256, artifact.size_bytes
            )
            spool.close()
    except (ObjectMissingError, StorageUnavailableError):
        return False
    return True
